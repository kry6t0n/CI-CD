"""Package and verify an immutable Docker release without application secrets."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess


def docker(*args, timeout=300):
    return subprocess.check_output(['docker', *map(str, args)], timeout=timeout).decode().strip()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(part)
    return h.hexdigest()


def inspect_image(image):
    result = json.loads(docker('image', 'inspect', image))[0]
    if result['Os'] != 'linux' or result['Architecture'] != 'amd64':
        raise ValueError('Expected a Linux amd64 image')
    return result


def package(image, commit, output):
    if not re.fullmatch('[a-f0-9]{40}', commit):
        raise ValueError('Expected full Git revision')
    meta = inspect_image(image)
    output = Path(output)
    if output.exists():
        existing = verify(output, commit)
        if existing['image'] != meta['Id']:
            raise ValueError('Cached release uses a different image')
        return existing
    output.mkdir(parents=True, exist_ok=False)
    archive = output / 'image.tar.gz'
    with archive.open('wb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', mtime=0) as stream:
        process = subprocess.Popen(['docker', 'image', 'save', meta['Id']], stdout=subprocess.PIPE)
        try:
            for part in iter(lambda: process.stdout.read(1024 * 1024), b''):
                stream.write(part)
        finally:
            process.stdout.close()
            code = process.wait(timeout=300)
        if code:
            raise ValueError('Image export failed')
    manifest = {'schema': 1, 'project': 'designer-web', 'commit': commit,
                'image': meta['Id'], 'archive_sha256': digest(archive)}
    (output / 'release.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    return manifest


def package_local(image, commit, output):
    """Keep the image in Docker's content store; no redundant save/load on one VM."""
    if not re.fullmatch('[a-f0-9]{40}', commit):
        raise ValueError('Expected full Git revision')
    metadata = inspect_image(image)
    output = Path(output)
    if output.exists():
        existing = verify(output, commit)
        if existing['image'] != metadata['Id']:
            raise ValueError('Cached release uses a different image')
        return existing
    output.mkdir(parents=True, exist_ok=False)
    manifest = {'schema': 2, 'project': 'designer-web', 'commit': commit,
                'image': metadata['Id'], 'local_only': True}
    (output / 'release.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    return manifest


def verify(directory, expected_commit=None):
    directory = Path(directory)
    manifest = json.loads((directory / 'release.json').read_text(encoding='utf-8'))
    if (manifest.get('schema') not in (1, 2) or manifest.get('project') != 'designer-web'
            or not re.fullmatch('[a-f0-9]{40}', manifest.get('commit', ''))
            or not re.fullmatch('sha256:[a-f0-9]{64}', manifest.get('image', ''))):
        raise ValueError('Invalid designer release manifest')
    if expected_commit and manifest['commit'] != expected_commit:
        raise ValueError('Release revision mismatch')
    if manifest['schema'] == 2:
        if manifest.get('local_only') is not True or inspect_image(manifest['image'])['Id'] != manifest['image']:
            raise ValueError('Local image identity mismatch')
    elif digest(directory / 'image.tar.gz') != manifest.get('archive_sha256'):
        raise ValueError('Image archive checksum mismatch')
    return manifest


def load(directory, expected_commit=None):
    meta = verify(directory, expected_commit)
    try:
        image = inspect_image(meta['image'])
    except subprocess.CalledProcessError:
        if meta['schema'] == 2:
            raise ValueError('Local release image is no longer available')
        docker('image', 'load', '--input', Path(directory) / 'image.tar.gz')
        image = inspect_image(meta['image'])
    if image['Id'] != meta['image']:
        raise ValueError('Loaded image identity mismatch')
    return meta


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='command', required=True)
    command = commands.add_parser('package')
    command.add_argument('--image', required=True)
    command.add_argument('--commit', required=True)
    command.add_argument('--output', type=Path, required=True)
    command = commands.add_parser('verify')
    command.add_argument('--directory', type=Path, required=True)
    command.add_argument('--commit')
    args = parser.parse_args()
    result = package(args.image, args.commit, args.output) if args.command == 'package' else verify(args.directory, args.commit)
    print(json.dumps(result))
