"""
Unit tests for POST /jobs/batch (trigger_batch_jobs.py).

The container runs the submitted command through `eval`, so every job in a
bulk request must pass the same command/source validation as POST /jobs.
"""
import json

import pytest

from conftest import api_event

VALID_CMD = 'atx custom def exec -n AWS/java-version-upgrade -p /source/repo -x -t'
VALID_SRC = 'https://github.com/aws-samples/spring-petclinic.git'


def bulk_body(*jobs):
    return {'batchName': 'unit-test', 'jobs': list(jobs)}


# --- allowed requests -------------------------------------------------------

def test_valid_bulk_request_is_accepted(bulk):
    mod, s3, _, lam, ctx = bulk
    resp = mod.lambda_handler(api_event(bulk_body(
        {'source': VALID_SRC, 'command': VALID_CMD, 'jobName': 'repo1'},
        {'source': 's3://atx-source-bucket/uploads/repo2.zip', 'command': VALID_CMD},
    )), ctx)
    assert resp['statusCode'] == 200
    s3.put_object.assert_called_once()
    lam.invoke.assert_called_once()


def test_async_submission_uses_per_job_output_prefix(bulk):
    mod, _, batch, _, ctx = bulk
    mod.lambda_handler({'isAsync': True, 'batchId': 'batch-1', 'batchName': 'b',
                        'totalJobs': 1,
                        'jobs': [{'source': VALID_SRC, 'command': VALID_CMD,
                                  'jobName': 'repo1'}]}, ctx)
    cmd = batch.submit_job.call_args.kwargs['containerOverrides']['command']
    assert cmd[cmd.index('--output') + 1] == 'transformations/repo1/'


# --- rejected requests ------------------------------------------------------

@pytest.mark.parametrize('command', [
    'atx custom def list; curl http://example.com',
    'atx custom def list && id',
    'atx custom def list | sh',
    'atx `id`',
    'atx $(id)',
    'rm -rf /',
    'curl http://example.com',
])
def test_command_injection_is_rejected(bulk, command):
    mod, s3, batch, lam, ctx = bulk
    resp = mod.lambda_handler(api_event(bulk_body(
        {'source': VALID_SRC, 'command': VALID_CMD},
        {'source': VALID_SRC, 'command': command},
    )), ctx)
    assert resp['statusCode'] == 400, f'command={command!r} was accepted'
    s3.put_object.assert_not_called()
    lam.invoke.assert_not_called()
    batch.submit_job.assert_not_called()


@pytest.mark.parametrize('source', [
    'file:///etc/passwd',
    'http://example.com/repo',
    'ftp://example.com/repo.git',
    'https://evil.example/r;make;.git',
    's3://atx-output-bucket/transformations/other-job/',
])
def test_invalid_source_is_rejected(bulk, source):
    mod, s3, _, lam, ctx = bulk
    resp = mod.lambda_handler(api_event(bulk_body({'source': source, 'command': VALID_CMD})), ctx)
    assert resp['statusCode'] == 400, f'source={source!r} was accepted'
    s3.put_object.assert_not_called()
    lam.invoke.assert_not_called()


@pytest.mark.parametrize('job_name', ['../evil', 'a/b', 'x' * 129, 'has space'])
def test_invalid_job_name_is_rejected(bulk, job_name):
    mod, s3, _, lam, ctx = bulk
    resp = mod.lambda_handler(api_event(bulk_body(
        {'source': VALID_SRC, 'command': VALID_CMD, 'jobName': job_name})), ctx)
    assert resp['statusCode'] == 400, f'jobName={job_name!r} was accepted'
    s3.put_object.assert_not_called()
    lam.invoke.assert_not_called()


def test_async_path_revalidates_command(bulk):
    """Defense in depth: async worker refuses an unvalidated command."""
    mod, _, batch, _, ctx = bulk
    mod.lambda_handler({'isAsync': True, 'batchId': 'batch-1', 'batchName': 'b',
                        'totalJobs': 1,
                        'jobs': [{'source': VALID_SRC, 'command': 'atx x; id',
                                  'jobName': 'repo1'}]}, ctx)
    batch.submit_job.assert_not_called()


def test_batch_ids_are_unique_within_a_second(bulk):
    mod, s3, _, _, ctx = bulk
    body = bulk_body({'source': VALID_SRC, 'command': VALID_CMD})
    ids = set()
    for _ in range(5):
        resp = mod.lambda_handler(api_event(body), ctx)
        ids.add(json.loads(resp['body'])['batchId'])
    assert len(ids) == 5


def test_non_object_body_is_400(bulk):
    mod, s3, _, lam, ctx = bulk
    resp = mod.lambda_handler({'body': '[]'}, ctx)
    assert resp['statusCode'] == 400
    lam.invoke.assert_not_called()
