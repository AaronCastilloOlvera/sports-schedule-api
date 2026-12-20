"""
AWS Lambda entry point for the API. Railway and local runs keep using main.py directly.

Secrets live in SSM Parameter Store under SSM_PREFIX (one parameter per env var) and are
loaded before importing main, because several modules read their env vars at import time.
"""
import os

import boto3


def _load_secrets():
    pages = boto3.client('ssm').get_paginator('get_parameters_by_path').paginate(
        Path=os.environ['SSM_PREFIX'], WithDecryption=True)
    for page in pages:
        for p in page['Parameters']:
            os.environ[p['Name'].rsplit('/', 1)[-1]] = p['Value']


_load_secrets()

from mangum import Mangum  # noqa: E402

from main import app  # noqa: E402

_http = Mangum(app, lifespan='off')


def handler(event, context):
    if event.get('warmup'):  # EventBridge ping that keeps an instance loaded
        return 'ok'
    return _http(event, context)
