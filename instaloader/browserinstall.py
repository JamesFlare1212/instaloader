from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from camoucore.camoucat.browser_pin import load_pin
from camoucore.camoucat.pkgman import OS_NAME, RepoConfig, launch_path, tagged_versions, unzip, verify_sha256, webdl

from .camoucattransport import browser_dir


def install():
    dest = browser_dir()
    if dest.is_dir():
        print(launch_path(dest))
        return
    pin = load_pin()
    if pin is None:
        raise RuntimeError('Missing Camoucat browser pin.')
    config = RepoConfig.find_by_name(pin.repo_name)
    if config is None:
        raise RuntimeError(f'Unknown Camoucat release source: {pin.repo_name}')
    assets = tagged_versions(config, pin.tag)
    asset = next((a for a in assets if a.version.full_string == pin.spec and a.sha256), None)
    if asset is None:
        raise RuntimeError(f'No verified {pin.spec} browser archive for this platform.')
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as stage, TemporaryFile(dir=dest.parent) as archive:
        webdl(asset.url, buffer=archive)
        verify_sha256(archive, asset.sha256)
        tree = Path(stage) / 'browser'
        unzip(archive, str(tree))
        if OS_NAME != 'win':
            for path in tree.rglob('*'):
                path.chmod(0o755)
        launch_path(tree)
        tree.rename(dest)
    print(launch_path(dest))


if __name__ == '__main__':
    install()
