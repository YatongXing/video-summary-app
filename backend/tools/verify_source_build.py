"""Build fresh API, Worker and Web images and run disposable source validation."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[2]
INFRASTRUCTURE = ('postgres:17-alpine', 'rustfs/rustfs:1.0.4')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--docker-context', default='desktop-linux')
    args = parser.parse_args()
    environment = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(('DOCKER_', 'COMPOSE_'))
    }
    docker = ['docker', '--context', args.docker_context]

    def run(command, *, cwd=ROOT):
        subprocess.run(command, cwd=cwd, env=environment, check=True)

    unique = uuid4().hex[:12]
    images = {
        'api': f'vsa-source-api:{unique}',
        'web': f'vsa-source-web:{unique}',
    }
    print('Source build tags: ' + json.dumps(images), flush=True)
    for image in INFRASTRUCTURE:
        if subprocess.run(docker + ['image', 'inspect', image], env=environment,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            run(docker + ['pull', image])

    run(docker + ['build', '--no-cache', '--target', 'runtime', '-t', images['api'], 'backend'])
    run(docker + ['build', '--no-cache', '-t', images['web'], '-f', 'deploy/Dockerfile.web', '.'])

    command = [
        sys.executable, str(ROOT / 'backend' / 'tools' / 'verify_s3_12.py'),
        '--docker-context', args.docker_context, '--stage-c-source',
        '--api-image', images['api'], '--worker-image', images['api'], '--web-image', images['web'],
    ]
    run(command)
    run(command + ['--deepseek'])


if __name__ == '__main__':
    main()
