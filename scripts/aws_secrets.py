"""
Uploads the API's secrets from the local .env to AWS SSM Parameter Store (SecureString, free tier).
lambda_api.py reads them at startup. Values are never printed.

Run from the repo root with an admin profile, and again whenever a secret changes:
    $env:AWS_PROFILE = "aaron-admin"
    venv\\Scripts\\python scripts\\aws_secrets.py
"""
import json
import os
import subprocess
import sys
import tempfile

from dotenv import dotenv_values

PREFIX = '/sports-schedule/api'
REGION = 'us-east-1'
NAMES = ['DATABASE_URL', 'REDIS_URL', 'API_URL', 'API_KEY',
         'ADMIN_USERNAME', 'ADMIN_PASSWORD_HASH', 'JWT_SECRET']

env = dotenv_values('.env')
missing = [n for n in NAMES if not env.get(n)]
if missing:
    sys.exit(f'Faltan en .env: {", ".join(missing)}. No subí nada.')

for name in NAMES:
    # Through a temp file, so the value doesn't show up in the process list.
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8') as f:
        json.dump({'Name': f'{PREFIX}/{name}', 'Value': env[name], 'Type': 'SecureString', 'Overwrite': True}, f)
    try:
        r = subprocess.run(['aws', 'ssm', 'put-parameter', '--region', REGION, '--cli-input-json', f'file://{f.name}'],
                           capture_output=True, text=True)
    finally:
        os.unlink(f.name)
    if r.returncode != 0:
        sys.exit(f'{name}: ERROR\n{r.stderr}')
    print(f'{name}: ok')
