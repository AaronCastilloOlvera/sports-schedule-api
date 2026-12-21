"""
Uploads the secrets from the local .env to AWS SSM Parameter Store (SecureString, free tier).
lambda_api.py reads /api; lambda_jobs.py reads /api and /jobs. Values are never printed.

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

REGION = 'us-east-1'
SECRETS = {
    '/sports-schedule/api': ['DATABASE_URL', 'REDIS_URL', 'API_URL', 'API_KEY',
                             'ADMIN_USERNAME', 'ADMIN_PASSWORD_HASH', 'JWT_SECRET'],
    '/sports-schedule/jobs': ['TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID'],
}

env = dotenv_values('.env')
missing = [n for names in SECRETS.values() for n in names if not env.get(n)]
if missing:
    sys.exit(f'Faltan en .env: {", ".join(missing)}. No subí nada.')

for prefix, name in [(p, n) for p, names in SECRETS.items() for n in names]:
    # Through a temp file, so the value doesn't show up in the process list.
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8') as f:
        json.dump({'Name': f'{prefix}/{name}', 'Value': env[name], 'Type': 'SecureString', 'Overwrite': True}, f)
    try:
        r = subprocess.run(['aws', 'ssm', 'put-parameter', '--region', REGION, '--cli-input-json', f'file://{f.name}'],
                           capture_output=True, text=True)
    finally:
        os.unlink(f.name)
    if r.returncode != 0:
        sys.exit(f'{name}: ERROR\n{r.stderr}')
    print(f'{name}: ok')
