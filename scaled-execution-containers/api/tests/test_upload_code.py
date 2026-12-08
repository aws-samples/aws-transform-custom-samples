"""POST /upload must return an s3Path that POST /jobs accepts."""
import json
import os
from unittest.mock import MagicMock

import pytest

from conftest import api_event  # noqa: F401  (sets sys.path / region)

os.environ.setdefault('SOURCE_BUCKET', 'atx-source-bucket')
import upload_code  # noqa: E402
import validation  # noqa: E402


@pytest.fixture
def upload(monkeypatch):
    client = MagicMock()
    client.generate_presigned_url.return_value = 'https://example.invalid/presigned'
    monkeypatch.setattr(upload_code, 's3_client', client)
    monkeypatch.setattr(upload_code, 'SOURCE_BUCKET', 'atx-source-bucket')
    return upload_code, client


@pytest.mark.parametrize('filename', [
    'my-app.zip', 'My Project (v2).zip', '../../mcp-config/x.zip',
    'a;b&c.ZIP', 'dir\\\\evil.zip', '..zip',
])
def test_upload_path_is_accepted_by_jobs_source_validation(upload, filename):
    mod, client = upload
    resp = mod.lambda_handler(api_event({'filename': filename}), None)
    assert resp['statusCode'] == 200
    s3_path = json.loads(resp['body'])['s3Path']
    validation.validate_source(s3_path, 'atx-source-bucket')   # must not raise
    key = client.generate_presigned_url.call_args.kwargs['Params']['Key']
    assert key.startswith('uploads/') and '..' not in key.split('/')[2]
    assert key.count('/') == 2
