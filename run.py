import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
WORK = ROOT / '.work'
PYTHON = ROOT / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def main():
    if sys.version_info < (3, 13):
        sys.exit('This fork requires Python 3.13 or newer.')
    temp = WORK / 'tmp'
    temp.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = dict(os.environ, TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp),
               PIP_CACHE_DIR=str(WORK / 'pip'), XDG_CACHE_HOME=str(WORK / 'cache'),
               PLAYWRIGHT_BROWSERS_PATH=str(WORK / 'playwright'),
               MYPY_CACHE_DIR=str(WORK / 'mypy'), PYLINTHOME=str(WORK / 'pylint'))
    args = sys.argv[1:]
    if args == ['--setup']:
        if not PYTHON.exists():
            subprocess.run([sys.executable, '-m', 'venv', ROOT / '.venv'], env=env, check=True)
        subprocess.run([PYTHON, '-m', 'pip', 'install', '-e', '.'], cwd=ROOT, env=env, check=True)
        return subprocess.call([PYTHON, '-m', 'instaloader.browserinstall'], cwd=ROOT, env=env)
    if not PYTHON.exists():
        sys.exit('Run python run.py --setup first.')
    command = args[1:] if args[:1] == ['--python'] else ['-m', 'instaloader', *args]
    return subprocess.call([PYTHON, *command], env=env)


if __name__ == '__main__':
    sys.exit(main())
