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
    'batch-jobs/',                       # overwrites bulk-submission results
    'mcp-config/',                       # outside the transformations/ prefix
    '',                                  # bucket root (empty string is explicit)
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
    'MCP_CONFIG_PATH',
    'AWS_ACCESS_KEY_ID',    # swap credentials
    'AWS_SECRET_ACCESS_KEY',
    'AWS_SESSION_TOKEN',
    'AWS_DEFAULT_REGION',
    'AWS_CONTAINER_CREDENTIALS_FULL_URI',
    'HOME',
    'PATH',
    'BASH_ENV',             # code execution on shell start
    'LD_PRELOAD',
    'NODE_OPTIONS',
    'PYTHONPATH',
    'lower_case',           # not a conventional env var name
    '1STARTS_WITH_DIGIT',
    'HAS-DASH',
])
def test_reserved_or_malformed_environment_is_rejected(single, name):
    mod, batch = single
    resp = mod.lambda_handler(api_event({'command': VALID_CMD,
                                         'environment': {name: 'x'}}), None)
    assert resp['statusCode'] == 400, f'environment {name!r} was accepted'
    batch.submit_job.assert_not_called()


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
