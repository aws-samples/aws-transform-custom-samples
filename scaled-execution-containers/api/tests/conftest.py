"""
Shared fixtures for Lambda handler unit tests.

The Lambda modules create boto3 clients at import time, so a region must be
set before import. AWS clients are replaced with MagicMocks per test; no AWS
calls are made.
"""
import json
import os
import sys
from unittest.mock import MagicMock

import pytest

# Keep __pycache__ out of api/lambda, which CDK zips into the Lambda asset.
sys.dont_write_bytecode = True
os.environ.setdefault('AWS_DEFAULT_REGION', 'us-east-1')
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'lambda'))

import trigger_job  # noqa: E402
import trigger_batch_jobs  # noqa: E402


def api_event(body):
    """Build a minimal API Gateway proxy event."""
    return {'body': json.dumps(body)}


@pytest.fixture
def single(monkeypatch):
    """trigger_job module with a mocked Batch client."""
    batch = MagicMock()
    batch.submit_job.return_value = {'jobId': 'job-123', 'jobName': 'test-job'}
    monkeypatch.setattr(trigger_job, 'batch', batch)
    monkeypatch.setenv('S3_BUCKET', 'atx-output-bucket')
    monkeypatch.setenv('SOURCE_BUCKET', 'atx-source-bucket')
    return trigger_job, batch


@pytest.fixture
def bulk(monkeypatch):
    """trigger_batch_jobs module with mocked S3, Batch and Lambda clients."""
    s3, batch, lam = MagicMock(), MagicMock(), MagicMock()
    batch.submit_job.return_value = {'jobId': 'job-123'}
    monkeypatch.setattr(trigger_batch_jobs, 's3', s3)
    monkeypatch.setattr(trigger_batch_jobs, 'batch', batch)
    monkeypatch.setattr(trigger_batch_jobs, 'lambda_client', lam)
    monkeypatch.setenv('SOURCE_BUCKET', 'atx-source-bucket')
    monkeypatch.setenv('OUTPUT_BUCKET', 'atx-output-bucket')
    monkeypatch.setenv('JOB_QUEUE', 'atx-job-queue')
    monkeypatch.setenv('JOB_DEFINITION', 'atx-transform-job')
    context = MagicMock()
    context.function_name = 'atx-trigger-batch-jobs'
    return trigger_batch_jobs, s3, batch, lam, context
