import os


def load_ssm_secrets():
    """Copies every SSM parameter under SSM_PREFIX (comma-separated paths) into os.environ,
    one env var per parameter, named after its last path segment. Lambda entry points call
    this before importing app code, because several modules read their env vars at import."""
    import boto3

    paginator = boto3.client('ssm').get_paginator('get_parameters_by_path')
    for prefix in os.environ['SSM_PREFIX'].split(','):
        for page in paginator.paginate(Path=prefix.strip(), WithDecryption=True):
            for p in page['Parameters']:
                os.environ[p['Name'].rsplit('/', 1)[-1]] = p['Value']
