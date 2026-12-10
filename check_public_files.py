"""Check tracked public sources without printing matching secret values."""
import ipaddress
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
TOKEN_PATTERNS = (
    re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    re.compile(r'gh[pousr]_[A-Za-z0-9]{20,}'),
    re.compile(r'github_pat_[A-Za-z0-9_]{30,}'),
    re.compile(r'\b\d{7,12}:[A-Za-z0-9_-]{30,}\b'),
    re.compile(r'(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?)://[^\s:/]+:[^\s@]+@', re.I),
    re.compile(r'[A-Za-z]:\\Users\\[^\s\\]+\\', re.I),
)
PRIVATE_SUFFIXES = {'.sqlite','.sqlite3','.db','.dump','.pem','.key','.pfx','.p12','.xlsx','.xlsm','.wav','.mp3','.mkv','.mp4','.log','.zip'}


def inspect(name, data):
    path = Path(name)
    if path.name.startswith('.env') or path.suffix.lower() in PRIVATE_SUFFIXES:
        return ['private file type']
    errors = []
    text = data.decode('utf-8', errors='replace')
    for line_number, line in enumerate(text.splitlines(), 1):
        if any(pattern.search(line) for pattern in TOKEN_PATTERNS):
            errors.append(f'line {line_number}: possible credential or local user path')
        for value in re.findall(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])', line):
            try:
                address = ipaddress.ip_address(value)
            except ValueError:
                continue
            # Test loopback and RFC 5737 documentation networks are public examples.
            if address.is_loopback or address in ipaddress.ip_network('192.0.2.0/24') or address in ipaddress.ip_network('198.51.100.0/24') or address in ipaddress.ip_network('203.0.113.0/24'):
                continue
            if any(address in ipaddress.IPv4Network(network) for network in ((0x0A000000, 8), (0xAC100000, 12), (0xC0A80000, 16))):
                errors.append(f'line {line_number}: internal network address')
    return errors


def main():
    staged = '--staged' in sys.argv
    files = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
    failed = False
    for name in filter(None, files):
        if staged:
            data = subprocess.check_output(['git', 'show', ':' + name], cwd=ROOT)
        else:
            path = ROOT / name
            if not path.is_file():
                continue
            data = path.read_bytes()
        for error in inspect(name, data):
            print(name + ': ' + error);failed = True
    if not failed:
        print('Tracked public files passed the credential/private-data checks.')
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
