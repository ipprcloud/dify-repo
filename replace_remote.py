"""Replace only the existing Dify stack with the explicitly authorized local snapshot."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

stage = Path('/home/azureuser/dify-deploy-20261103-b876795')
base = Path('/opt/sanhua-dify')
compose = ['docker', 'compose', '-p', 'sanhua', '--project-directory', str(base)]


def run(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def extract(archive, destination):
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    with tarfile.open(archive) as handle:
        members = handle.getmembers()
        for member in members:
            target = (root / member.name).resolve()
            if target != root and root not in target.parents:
                raise ValueError('Archive member escapes destination')
            if member.islnk():
                link = (root / member.linkname).resolve()
                if link != root and root not in link.parents:
                    raise ValueError('Archive hard link escapes destination')
            if member.issym():
                link = (target.parent / member.linkname).resolve()
                if link != root and root not in link.parents:
                    prefix = member.name.rstrip('/') + '/'
                    if any(other.name.startswith(prefix) for other in members):
                        raise ValueError('Archive writes through an external symbolic link')
        handle.extractall(destination, members=members, filter='fully_trusted')


def clear_directory(relative):
    target = base / relative
    resolved = target.resolve()
    if resolved == base.resolve() or base.resolve() not in resolved.parents or target.is_symlink():
        raise ValueError('Refusing an unexpected replacement path')
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    return target


manifest = json.loads((stage / 'manifest.json').read_text(encoding='utf-8-sig'))
for item in manifest['files']:
    path = stage / item['name']
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(8 * 1024 * 1024), b''):
            digest.update(chunk)
    if path.stat().st_size != item['bytes'] or digest.hexdigest() != item['sha256']:
        raise ValueError('Transfer checksum mismatch: ' + path.name)
print('TRANSFER_VERIFIED', flush=True)

settings = json.loads((stage / 'runtime-secrets.json').read_text())
run(['docker', 'image', 'load', '--input', str(stage / 'api-image.tar')])
print('IMAGE_LOADED', flush=True)

override_path = base / 'docker-compose.override.yaml'
override = override_path.read_text()
for name in ['api', 'worker', 'worker_beat']:
    pattern = re.compile(r'(?ms)^  ' + name + r':\n(.*?)(?=^  [A-Za-z_][A-Za-z_0-9]*:|^networks:|^volumes:|\Z)')
    match = pattern.search(override)
    if not match:
        raise ValueError('Service override missing: ' + name)
    block = match.group(1)
    block, count = re.subn(r'(?m)^    image: .+$', '    image: ' + manifest['image'], block)
    if count != 1:
        raise ValueError('Unexpected image override: ' + name)
    if '    env_file:' not in block:
        block = '    env_file:\n      - .env.agent365\n' + block
    override = override[:match.start(1)] + block + override[match.end(1):]

agent_file = base / '.env.agent365'
lines = []
for key, value in sorted(settings.items()):
    if key.startswith('AGENT365_'):
        lines.append(key + "='" + value.replace("'", "\\'") + "'")
agent_file.write_text('\n'.join(lines) + '\n')
os.chmod(agent_file, 0o600)

env_path = base / '.env'
env = env_path.read_text()
secret = settings['SECRET_KEY']
if not re.fullmatch(r'[A-Za-z0-9_+=/.-]+', secret):
    raise ValueError('Unexpected secret encoding; refusing ambiguous dotenv interpolation')
env, count = re.subn(r'(?m)^SECRET_KEY=.*$', lambda _: 'SECRET_KEY=' + secret, env)
if count != 1:
    raise ValueError('Expected exactly one SECRET_KEY setting')
env_path.write_text(env)
os.chmod(env_path, 0o600)
override_path.write_text(override)
run(compose + ['config', '--quiet'])
config = json.loads(subprocess.check_output(compose + ['config', '--format', 'json']))
for name in ['api', 'worker', 'worker_beat']:
    service = config['services'][name]
    if service['image'] != manifest['image']:
        raise ValueError('Resolved image mismatch')
    for key, value in settings.items():
        if str(service['environment'].get(key)) != value:
            raise ValueError('Resolved environment mismatch: ' + name + '.' + key)
assert config['services']['api']['environment']['SERVER_WORKER_CLASS'] == 'gthread'
print('CONFIG_VERIFIED', flush=True)

run(compose + ['stop', '--timeout', '30', 'nginx', 'worker_beat', 'worker', 'api', 'plugin_daemon', 'weaviate', 'redis'])
print('DIFY_STOPPED_FOR_REPLACEMENT', flush=True)
for database in ['dify', 'dify_plugin']:
    run(['docker', 'exec', 'sanhua-db_postgres-1', 'dropdb', '-U', 'postgres', '--if-exists', '--force', database])
    run(['docker', 'exec', 'sanhua-db_postgres-1', 'createdb', '-U', 'postgres', '-O', 'postgres', database])
    with (stage / (database + '.dump')).open('rb') as source:
        run(['docker', 'exec', '-i', 'sanhua-db_postgres-1', 'pg_restore', '-U', 'postgres',
             '--exit-on-error', '--single-transaction', '--no-owner', '--no-acl', '-d', database], stdin=source)
    print('RESTORED_DATABASE', database, flush=True)

for relative, archive in [
    ('volumes/app/storage', 'app-storage.tar.gz'),
    ('volumes/plugin_daemon', 'plugins.tar.gz'),
    ('volumes/weaviate', 'weaviate.tar.gz'),
]:
    target = clear_directory(relative)
    extract(stage / archive, target)
    print('RESTORED_FILES', relative, flush=True)
clear_directory('volumes/redis/data')
run(['chown', '-R', '1001:1001', str(base / 'volumes/app/storage')])
source = clear_directory('source')
extract(stage / 'source.tar.gz', source)
print('SOURCE_REPLACED', manifest['commit'], flush=True)
run(compose + ['up', '-d', '--no-build'])
run(compose + ['restart', 'nginx'])

actual = json.loads(subprocess.check_output([
    'docker', 'exec', 'sanhua-db_postgres-1', 'psql', '-U', 'postgres', '-d', 'dify', '-Atc',
    "SELECT json_build_object('apps',(SELECT count(*) FROM apps),'messages',(SELECT count(*) FROM messages),"
    "'datasets',(SELECT count(*) FROM datasets),'accounts',(SELECT count(*) FROM accounts));",
]))
expected = json.loads((stage / 'inventory.json').read_text())
for key in ['apps', 'messages', 'datasets', 'accounts']:
    if actual[key] != expected[key]:
        raise ValueError('Restored data count mismatch: ' + key)
marker = {'commit': manifest['commit'], 'image': manifest['image'], 'data_counts': actual,
          'source': str(source), 'previous_data_backed_up': False}
(base / 'deployment-current.json').write_text(json.dumps(marker, indent=2))
print('DEPLOYMENT_APPLIED', json.dumps(marker), flush=True)
