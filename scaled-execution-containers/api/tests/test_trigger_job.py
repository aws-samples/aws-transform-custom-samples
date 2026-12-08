"""
Unit tests for POST /jobs (trigger_job.py).

Covers both directions: well-formed requests are submitted, and requests that
try to write outside the per-job output prefix or override container
configuration are rejected before anything reaches AWS Batch.
"""
import json

import pytest

from conftest import api_event

VALID_CMD = 'atx custom def exec -n AWS/java-version-upgrade -p /source/repo -x -t'
VALID_SRC = 'https://github.com/aws-samples/spring-petclinic.git'


def submitted_command(batch):
    return batch.submit_job.call_args.kwargs['containerOverrides']['command']


def submitted_env(batch):
    return batch.submit_job.call_args.kwargs['containerOverrides']['environment']


# --- allowed requests -------------------------------------------------------

def test_default_output_is_per_job_prefix(single):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'source': VALID_SRC, 'command': VALID_CMD,
                                         'jobName': 'petclinic-upgrade'}), None)
    assert resp['statusCode'] == 200
    cmd = submitted_command(batch)
    assert cmd[cmd.index('--output') + 1] == 'transformations/petclinic-upgrade/'


@pytest.mark.parametrize('output', [
    'transformations/',
    'transformations/team-a/',
    'transformations/team-a/run-1/',
    'transformations/team_b',
])
def test_output_under_transformations_is_allowed(single, output):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD, 'output': output}), None)
    assert resp['statusCode'] == 200
    cmd = submitted_command(batch)
    assert cmd[cmd.index('--output') + 1] == output


@pytest.mark.parametrize('extra', [
    {'jobName': None}, {'jobName': ''}, {'output': None}, {'output': ''},
    {'environment': None}, {'environment': {}}, {'source': None}, {'source': ''},
])
def test_empty_optional_fields_fall_back_to_defaults(single, extra):
    """null/empty optional fields behave as omitted (backward compatible)."""
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD, **extra}), None)
    assert resp['statusCode'] == 200, f'{extra} was rejected'
    cmd = submitted_command(batch)
    assert cmd[cmd.index('--output') + 1].startswith('transformations/')


@pytest.mark.parametrize('source', [
    'https://github.com/aws-samples/spring-petclinic.git',
    'https://git.example.com/team/repo.git',
    's3://atx-source-bucket/uploads/1234/app.zip',
    's3://atx-source-bucket/uploads/1234/project/',
])
def test_valid_sources_are_accepted(single, source):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD, 'source': source}), None)
    assert resp['statusCode'] == 200, f'source={source!r} was rejected'


@pytest.mark.parametrize('source', [
    'https://evil.example/r;make;.git',     # clone dir name reaches eval
    'https://evil.example/r&id&.git',
    'https://evil.example/$(id).git',
    "https://evil.example/r'x.git",
    'https://evil.example/r x.git',
    's3://atx-output-bucket/transformations/other-job/',   # not the source bucket
    's3://some-other-bucket/app.zip',
    's3://atx-source-bucket/uploads/../mcp-config/',
    'file:///etc/passwd',
    'http://github.com/a/b.git',
])
def test_unsafe_sources_are_rejected(single, source):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD, 'source': source}), None)
    assert resp['statusCode'] == 400, f'source={source!r} was accepted'
    batch.submit_job.assert_not_called()


def test_custom_environment_is_passed_through(single):
    mod, batch = single
    resp = mod.lambda_handler(api_event({
        'command': VALID_CMD,
        'environment': {'ATX_SHELL_TIMEOUT': '86400', 'CUSTOM_VAR': 'value'},
    }), None)
    assert resp['statusCode'] == 200
    env = {e['name']: e['value'] for e in submitted_env(batch)}
    assert env['ATX_SHELL_TIMEOUT'] == '86400'
    assert env['CUSTOM_VAR'] == 'value'
    assert env['S3_BUCKET'] == 'atx-output-bucket'


# --- rejected requests ------------------------------------------------------

@pytest.mark.parametrize('output', [
    'batch-jobs/',                       # outside the transformations/ prefix
    'mcp-config/',                       # outside the transformations/ prefix
    '/',                                 # bucket root
    '/transformations/x/',               # leading slash
    'transformations/../batch-jobs/',    # traversal
    'transformations/./x/',              # dot segment
    'transformations//x/',               # empty segment
    's3://attacker-bucket/x/',           # full URL
    'transformations/x y/',              # whitespace
    'transformations/$(id)/',            # shell metacharacters
    123,                                 # wrong type
])
def test_output_outside_job_prefix_is_rejected(single, output):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD, 'output': output}), None)
    assert resp['statusCode'] == 400, f'output={output!r} was accepted'
    batch.submit_job.assert_not_called()


@pytest.mark.parametrize('name', [
    'S3_BUCKET',            # redirect uploads
    'SOURCE_BUCKET',        # redirect MCP config / source reads
    'MCP_CONFIG_KEY',
    'AWS_ACCESS_KEY_ID',    # swap credentials
    'AWS_CONTAINER_CREDENTIALS_FULL_URI',
    'HOME',
    'PATH',
    'BASH_ENV',             # code execution on shell start
    'LD_PRELOAD',
    'NODE_OPTIONS',
    'PYTHONPATH',
    'JAVA_TOOL_OPTIONS',
    'GIT_CONFIG_COUNT',     # git config injection (core.fsmonitor etc.)
    'GIT_CONFIG_KEY_0',
    'GIT_ASKPASS',
    'GIT_SSH_COMMAND',
    'HTTPS_PROXY',          # traffic interception
    'HTTP_PROXY',
    'NO_PROXY',
    'PERL5OPT',
    'NODE_EXTRA_CA_CERTS',
    'SSL_CERT_FILE',
    'NPM_CONFIG_REGISTRY',
    'PIP_INDEX_URL',
    'MAVEN_OPTS',
    'ATX_SOMETHING_ELSE',   # only ATX_SHELL_TIMEOUT is allowlisted
    'lower_case',           # not a conventional env var name
    '1STARTS_WITH_DIGIT',
    'HAS-DASH',
])
def test_non_allowlisted_environment_is_rejected(single, name):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD,
                                         'environment': {name: 'x'}}), None)
    assert resp['statusCode'] == 400, f'environment {name!r} was accepted'
    batch.submit_job.assert_not_called()


@pytest.mark.parametrize('name', [
    'ATX_SHELL_TIMEOUT', 'GIT_USER_EMAIL', 'GIT_USER_NAME', 'JAVA_VERSION',
    'PYTHON_VERSION', 'NODE_VERSION', 'CUSTOM_VAR', 'APP_FEATURE_FLAG',
])
def test_allowlisted_environment_is_accepted(single, name):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD,
                                         'environment': {name: 'v'}}), None)
    assert resp['statusCode'] == 200, f'environment {name!r} was rejected'


def test_environment_must_be_object(single):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD,
                                         'environment': ['S3_BUCKET=x']}), None)
    assert resp['statusCode'] == 400
    batch.submit_job.assert_not_called()


@pytest.mark.parametrize('job_name', ['../evil', 'a/b', 'x' * 129, 'has space'])
def test_invalid_job_name_is_rejected(single, job_name):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD, 'jobName': job_name}), None)
    assert resp['statusCode'] == 400, f'jobName={job_name!r} was accepted'
    batch.submit_job.assert_not_called()


@pytest.mark.parametrize('command', [
    'atx custom def list; curl http://example.com',
    'atx custom def list && id',
    'atx $(id)',
    'rm -rf /',
])
def test_command_injection_is_rejected(single, command):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': command}), None)
    assert resp['statusCode'] == 400
    batch.submit_job.assert_not_called()


def test_error_response_shape(single):
    mod, _ = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD, 'output': 'batch-jobs/'}), None)
    assert 'error' in json.loads(resp['body'])


def test_s3_source_rejected_when_source_bucket_unset(single, monkeypatch):
    """Fail closed: without SOURCE_BUCKET no s3:// source is trusted."""
    mod, batch = single
    monkeypatch.delenv('SOURCE_BUCKET')
    resp = mod.lambda_handler(api_event({'command': VALID_CMD,
                                         'source': 's3://any-bucket/app.zip'}), None)
    assert resp['statusCode'] == 400
    batch.submit_job.assert_not_called()


@pytest.mark.parametrize('command', [
    "atx custom def exec -n x -p y '",          # unclosed single quote
    'atx custom def exec -n x "abc',            # unclosed double quote
])
def test_unbalanced_quotes_are_rejected(single, command):
    """An open quote would swallow the container's appended -p path."""
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': command}), None)
    assert resp['statusCode'] == 400
    batch.submit_job.assert_not_called()


def test_balanced_quotes_are_accepted(single):
    mod, _ = single
    resp = mod.lambda_handler(api_event(
        {'command': 'atx custom def exec -n x --configuration "file://cfg.json"'}), None)
    assert resp['statusCode'] == 200


@pytest.mark.parametrize('body', ['[]', '"x"', '123'])
def test_non_object_body_is_400(single, body):
    mod, batch = single
    resp = mod.lambda_handler({'body': body}, None)
    assert resp['statusCode'] == 400
    batch.submit_job.assert_not_called()


@pytest.mark.parametrize('tags', ['x', ['a'], {'k': 1}])
def test_invalid_tags_are_400(single, tags):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD, 'tags': tags}), None)
    assert resp['statusCode'] == 400
    batch.submit_job.assert_not_called()


def test_500_does_not_leak_exception_text(single):
    mod, batch = single
    batch.submit_job.side_effect = RuntimeError('secret internal detail')
    resp = mod.lambda_handler(api_event({'command': VALID_CMD}), None)
    assert resp['statusCode'] == 500
    assert 'secret internal detail' not in resp['body']
