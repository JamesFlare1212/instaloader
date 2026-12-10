"""Load named profile scan tasks from TOML."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .browserpages import NAME
from .exceptions import InvalidArgumentException


SECTIONS = frozenset({'profile-pic', 'posts', 'stories', 'highlights', 'tagged', 'reels', 'igtv'})


@dataclass(frozen=True)
class ScanTask:
    login: str
    sections: frozenset[str]
    following: bool
    include: tuple[str, ...]
    exclude_ids: frozenset[int]
    sessionfile: str | None
    dirname_pattern: str | None

    @property
    def targets(self) -> list[str]:
        return ([f'@{self.login}'] if self.following else []) + list(self.include)


def _is_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def load_scan_tasks(filename: str, names: list[str] | None) -> list[tuple[str, ScanTask]]:
    try:
        with Path(filename).open('rb') as config_file:
            config = tomllib.load(config_file)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as err:
        raise InvalidArgumentException(f'Cannot read scan config {filename}: {err}') from err

    tasks = config.pop('tasks', None)
    if not isinstance(tasks, dict) or not tasks:
        raise InvalidArgumentException(f'{filename}: expected one or more [tasks.NAME] tables at the top level.')
    groups = {}
    for name, ids in config.items():
        if not isinstance(ids, list) or not all(_is_id(value) for value in ids):
            raise InvalidArgumentException(f'{filename}: ID group {name!r} must be a list of positive integer IDs.')
        groups[name] = frozenset(ids)
    if names is None:
        if len(tasks) != 1:
            raise InvalidArgumentException(f'{filename}: select a task with --task (available: {", ".join(tasks)}).')
        names = list(tasks)
    for name in names:
        if name not in tasks:
            raise InvalidArgumentException(f'{filename}: unknown task {name!r} (available: {", ".join(tasks)}).')
    return [(name, _parse_task(filename, name, tasks[name], groups)) for name in names]


def _parse_task(filename: str, name: str, task: object, groups: dict[str, frozenset[int]]) -> ScanTask:
    def invalid(message):
        return InvalidArgumentException(f'{filename}, task {name}: {message}')

    if not isinstance(task, dict):
        raise invalid('expected a [tasks.NAME] table for this task.')
    unknown = task.keys() - {
        'login', 'sections', 'following', 'include', 'exclude_ids', 'sessionfile', 'dirname_pattern',
    }
    if unknown:
        raise invalid(f'unknown setting(s): {", ".join(sorted(unknown))}.')
    login = task.get('login')
    if not isinstance(login, str) or not re.fullmatch(NAME, login):
        raise invalid('login must be an Instagram username without @.')
    sections = task.get('sections')
    if not isinstance(sections, list) or not sections or any(
        not isinstance(section, str) or section not in SECTIONS for section in sections
    ):
        raise invalid(f'sections must be a nonempty list of: {", ".join(sorted(SECTIONS))}.')
    following = task.get('following', False)
    if not isinstance(following, bool):
        raise invalid('following must be true or false.')
    include = task.get('include', [])
    if not isinstance(include, list) or any(not isinstance(user, str) or not re.fullmatch(NAME, user)
                                            for user in include):
        raise invalid('include must be a list of Instagram usernames without @.')
    if not following and not include:
        raise invalid('enable following or specify at least one username in include.')
    exclusions = task.get('exclude_ids', [])
    invalid_exclusions = 'exclude_ids must be a list of positive integer IDs or quoted ID group names.'
    if not isinstance(exclusions, list):
        raise invalid(invalid_exclusions)
    if exclusions and not following:
        raise invalid('exclude_ids requires following = true.')
    exclude_ids = set()
    for entry in exclusions:
        if _is_id(entry):
            exclude_ids.add(entry)
        elif isinstance(entry, str):
            if entry not in groups:
                raise invalid(f'exclude_ids references unknown ID group {entry!r}.')
            exclude_ids.update(groups[entry])
        else:
            raise invalid(invalid_exclusions)
    for key in ('sessionfile', 'dirname_pattern'):
        if key in task and (not isinstance(task[key], str) or not task[key].strip()):
            raise invalid(f'{key} must be a nonempty string.')
    usernames = tuple(dict.fromkeys(user.lower() for user in include))
    return ScanTask(login.lower(), frozenset(sections), following, usernames, frozenset(exclude_ids),
                    task.get('sessionfile'), task.get('dirname_pattern'))
