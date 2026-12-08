#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
End-to-end security checks for a deployed atx-transform-api.

Run against a non-production account. Checks:
  Auth    - unsigned calls denied; same-account callers need an identity policy
            scoped to THIS API ID (scoped role allowed, wrong-ID role and
            no-policy role denied)
  Config  - resource policy restricts to the deploying account, no
            unauthenticated methods, data trace off
  Input   - output prefix, reserved env vars and /jobs/batch command
            injection are rejected with 400; a valid job is still accepted

Any Batch job that gets submitted is terminated immediately. Temporary IAM
roles (ATXSecE2E-*) are created and deleted by the script.

Usage:
  AWS_PROFILE=<sandbox> python3 test/test_security_e2e.py [--region us-east-1]
Exit code 0 when every check passes.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

API_NAME = 'atx-transform-api'
STAGE = 'prod'
ROLE_PREFIX = 'ATXSecE2E-'
VALID_CMD = 'atx custom def list'
VALID_SRC = 'https://github.com/aws-samples/aws-transform-custom-samples.git'

results = []
submitted_jobs = []


def check(name, ok, detail=''):
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f'  ({detail})' if detail else ''))


def call(endpoint, method, path, body=None, creds=None, region='us-east-1'):
    """Return (status, parsed_body). creds=None sends an unsigned request."""
    url = endpoint.rstrip('/') + path
    data = json.dumps(body) if body is not None else None
    headers = {'Content-Type': 'application/json'}
    if creds is not None:
        req = AWSRequest(method=method, url=url, data=data, headers=headers)
        SigV4Auth(creds, 'execute-api', region).add_auth(req)
        headers = dict(req.headers)
    r = urllib.request.Request(url, data=data.encode() if data else None,
                               headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            raw = resp.read().decode()
            status = resp.status
    except urllib.error.HTTPError as e:
        raw, status = e.read().decode(), e.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def gateway_denied(status, body):
    """403 produced by API Gateway auth (not by a Lambda)."""
    if status != 403:
        return False
    msg = json.dumps(body)
    return ('Missing Authentication Token' in msg or 'not authorized' in msg
            or 'explicit deny' in msg.lower() or 'Forbidden' in msg)


def reached_lambda(status, body):
    return not gateway_denied(status, body) and status != 403


def track_job(status, body):
    if status == 200 and isinstance(body, dict) and body.get('batchJobId'):
        submitted_jobs.append(body['batchJobId'])


def make_role(iam, name, trust_arn, policy):
    iam.create_role(
        RoleName=name,
        AssumeRolePolicyDocument=json.dumps({
            'Version': '2012-10-17',
            'Statement': [{'Effect': 'Allow', 'Principal': {'AWS': trust_arn},
                           'Action': 'sts:AssumeRole'}]}),
        MaxSessionDuration=3600,
        Description='Temporary role for atx-transform-api security e2e test',
        Tags=[{'Key': 'purpose', 'Value': 'atx-security-e2e'}],
    )
    if policy:
        iam.put_role_policy(RoleName=name, PolicyName='invoke',
                            PolicyDocument=json.dumps(policy))


def delete_role(iam, name):
    try:
        for p in iam.list_role_policies(RoleName=name)['PolicyNames']:
            iam.delete_role_policy(RoleName=name, PolicyName=p)
        iam.delete_role(RoleName=name)
    except iam.exceptions.NoSuchEntityException:
        pass


def assume(sts, account, name, region, attempts=12):
    arn = f'arn:aws:iam::{account}:role/{name}'
    for i in range(attempts):  # IAM is eventually consistent
        try:
            c = sts.assume_role(RoleArn=arn, RoleSessionName='atx-sec-e2e',
                                DurationSeconds=900)['Credentials']
            return boto3.Session(aws_access_key_id=c['AccessKeyId'],
                                 aws_secret_access_key=c['SecretAccessKey'],
                                 aws_session_token=c['SessionToken'],
                                 region_name=region).get_credentials()
        except sts.exceptions.ClientError:
            time.sleep(5)
    raise RuntimeError(f'could not assume {arn}')


def caller_role_arn(identity):
    """assumed-role/<Role>/<session> -> role ARN usable as a trust principal."""
    arn = identity['Arn']
    if ':assumed-role/' in arn:
        role = arn.split(':assumed-role/')[1].split('/')[0]
        return f"arn:aws:iam::{identity['Account']}:role/{role}"
    return arn


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--region', default='us-east-1')
    ap.add_argument('--skip-roles', action='store_true',
                    help='skip the scoped / wrong-ID / no-policy role checks')
    args = ap.parse_args()

    session = boto3.Session(region_name=args.region)
    creds = session.get_credentials()
    sts, iam = session.client('sts'), session.client('iam')
    apigw, batch = session.client('apigateway'), session.client('batch')
    ident = sts.get_caller_identity()
    account = ident['Account']

    api_ids = [a['id'] for a in apigw.get_rest_apis(limit=500)['items'] if a['name'] == API_NAME]
    if len(api_ids) != 1:
        sys.exit(f'expected exactly one {API_NAME}, found {api_ids}')
    api_id = api_ids[0]
    endpoint = f'https://{api_id}.execute-api.{args.region}.amazonaws.com/{STAGE}'
    probe_path = f'/jobs/e2e-probe-{uuid.uuid4().hex[:8]}'  # GET: no side effects
    print(f'Account {account}  API {api_id}  caller {ident["Arn"]}\n')

    # ---------------- Config ----------------
    print('Config')
    api = apigw.get_rest_api(restApiId=api_id)
    policy = json.loads(api['policy'].replace('\\"', '"')) if api.get('policy') else None
    has_deny = bool(policy) and any(
        s.get('Effect') == 'Deny'
        and s.get('Condition', {}).get('StringNotEquals', {}).get('aws:PrincipalAccount') == account
        for s in policy.get('Statement', []))
    check('resource policy denies principals outside this account', has_deny,
          'no policy' if not policy else '')
    public_allow = bool(policy) and any(
        s.get('Effect') == 'Allow' and s.get('Principal') in ('*', {'AWS': '*'})
        and not s.get('Condition') for s in policy.get('Statement', []))
    check('resource policy has no unconditioned public Allow', not public_allow)

    unauth = []
    for res in apigw.get_resources(restApiId=api_id, limit=500)['items']:
        for m in res.get('resourceMethods', {}):
            meth = apigw.get_method(restApiId=api_id, resourceId=res['id'], httpMethod=m)
            if meth['authorizationType'] != 'AWS_IAM':
                unauth.append(f"{m} {res['path']}={meth['authorizationType']}")
    check('every method requires AWS_IAM', not unauth, ', '.join(unauth[:5]))

    stage = apigw.get_stage(restApiId=api_id, stageName=STAGE)
    trace = stage.get('methodSettings', {}).get('*/*', {}).get('dataTraceEnabled', False)
    check('data trace (full body logging) disabled', not trace)

    # ---------------- Auth ----------------
    print('\nAuth')
    s, b = call(endpoint, 'GET', probe_path, region=args.region)
    check('unsigned request is denied by API Gateway', gateway_denied(s, b), f'HTTP {s}')
    s, b = call(endpoint, 'POST', '/jobs', {'command': VALID_CMD}, region=args.region)
    check('unsigned POST /jobs is denied', gateway_denied(s, b), f'HTTP {s}')
    s, b = call(endpoint, 'GET', probe_path, creds=creds, region=args.region)
    check('signed same-account admin reaches the Lambda', reached_lambda(s, b), f'HTTP {s}')

    if not args.skip_roles:
        trust = caller_role_arn(ident)
        suffix = uuid.uuid4().hex[:6]
        roles = {
            'scoped': (f'{ROLE_PREFIX}Scoped-{suffix}',
                       f'arn:aws:execute-api:{args.region}:{account}:{api_id}/{STAGE}/*'),
            'wrongid': (f'{ROLE_PREFIX}WrongId-{suffix}',
                        f'arn:aws:execute-api:{args.region}:{account}:zzzzzzzzzz/{STAGE}/*'),
            'none': (f'{ROLE_PREFIX}NoPolicy-{suffix}', None),
        }
        try:
            for name, res in roles.values():
                pol = None if res is None else {
                    'Version': '2012-10-17',
                    'Statement': [{'Effect': 'Allow', 'Action': 'execute-api:Invoke',
                                   'Resource': res}]}
                make_role(iam, name, trust, pol)
            time.sleep(10)
            rc = {k: assume(sts, account, n, args.region) for k, (n, _) in roles.items()}
            time.sleep(5)

            # IAM eval of a fresh role can lag; retry the allowed case briefly
            for _ in range(6):
                s, b = call(endpoint, 'GET', probe_path, creds=rc['scoped'], region=args.region)
                if reached_lambda(s, b):
                    break
                time.sleep(5)
            check('role with execute-api:Invoke scoped to this API ID is allowed',
                  reached_lambda(s, b), f'HTTP {s}')
            s, b = call(endpoint, 'GET', probe_path, creds=rc['wrongid'], region=args.region)
            check('role scoped to a different API ID is denied', gateway_denied(s, b), f'HTTP {s}')
            s, b = call(endpoint, 'GET', probe_path, creds=rc['none'], region=args.region)
            check('same-account role with no identity policy is denied '
                  '(resource policy does not widen access)', gateway_denied(s, b), f'HTTP {s}')
        finally:
            for name, _ in roles.values():
                delete_role(iam, name)

    try:
        # ---------------- Input validation ----------------
        print('\nInput validation (signed admin)')
        probes = [
            ('POST /jobs output outside transformations/ is rejected', '/jobs',
             {'command': VALID_CMD, 'output': 'batch-jobs/e2e-probe/'}),
            ('POST /jobs output with traversal is rejected', '/jobs',
             {'command': VALID_CMD, 'output': 'transformations/../batch-jobs/'}),
            ('POST /jobs reserved env S3_BUCKET is rejected', '/jobs',
             {'command': VALID_CMD, 'environment': {'S3_BUCKET': 'e2e-probe-bucket'}}),
            ('POST /jobs reserved env AWS_ACCESS_KEY_ID is rejected', '/jobs',
             {'command': VALID_CMD, 'environment': {'AWS_ACCESS_KEY_ID': 'AKIAE2EPROBE'}}),
            ('POST /jobs source with shell metacharacters is rejected', '/jobs',
             {'command': VALID_CMD, 'source': 'https://example.invalid/r;echo;.git'}),
            ('POST /jobs reserved env GIT_CONFIG_COUNT is rejected', '/jobs',
             {'command': VALID_CMD, 'environment': {'GIT_CONFIG_COUNT': '1'}}),
            ('POST /jobs empty optional fields still accepted (back-compat)', '/jobs',
             {'command': VALID_CMD, 'jobName': 'e2e-probe-nulls', 'output': None,
              'environment': None}),
            ('POST /jobs command with unbalanced quote is rejected', '/jobs',
             {'command': "atx custom def exec -n x -p y '"}),
            ('POST /jobs invalid jobName is rejected', '/jobs',
             {'command': VALID_CMD, 'jobName': '../e2e-probe'}),
        ]
        for name, path, body in probes:
            s, b = call(endpoint, 'POST', path, body, creds=creds, region=args.region)
            track_job(s, b)
            expected = 200 if 'still accepted' in name else 400
            check(name, s == expected, f'HTTP {s}')

        s, b = call(endpoint, 'POST', '/jobs/batch', {
            'batchName': 'e2e-probe',
            'jobs': [{'source': VALID_SRC, 'jobName': 'e2e-probe-inject',
                      'command': 'atx custom def list; echo e2e-injection-probe'}]},
            creds=creds, region=args.region)
        check('POST /jobs/batch shell injection in command is rejected', s == 400, f'HTTP {s}')
        if s == 200 and isinstance(b, dict) and b.get('batchId'):
            # Baseline: the async worker submits the job; find and terminate it
            for _ in range(12):
                time.sleep(5)
                bs, bb = call(endpoint, 'GET', f"/jobs/batch/{b['batchId']}", creds=creds,
                              region=args.region)
                if bs == 200 and isinstance(bb, dict):
                    ids = [j.get('batchJobId') for j in bb.get('jobs', []) if j.get('batchJobId')]
                    if ids:
                        submitted_jobs.extend(ids)
                        break

        s, b = call(endpoint, 'POST', '/jobs', {'command': VALID_CMD, 'jobName': 'e2e-probe-valid',
                                                'environment': {'CUSTOM_VAR': 'e2e'}},
                    creds=creds, region=args.region)
        track_job(s, b)
        check('POST /jobs valid request is still accepted', s == 200, f'HTTP {s}')

    finally:
        # ---------------- Cleanup ----------------
        # Also sweep by name: async /jobs/batch submissions may not be listed yet
        time.sleep(10)
        for st in ('SUBMITTED', 'PENDING', 'RUNNABLE', 'STARTING', 'RUNNING'):
            for j in batch.list_jobs(jobQueue='atx-job-queue', jobStatus=st)['jobSummaryList']:
                if j['jobName'].startswith('e2e-probe') and j['jobId'] not in submitted_jobs:
                    submitted_jobs.append(j['jobId'])
        for job_id in submitted_jobs:
            try:
                batch.terminate_job(jobId=job_id, reason='atx security e2e probe')
            except Exception as e:  # noqa: BLE001
                print(f'  warning: could not terminate {job_id}: {e}')
        if submitted_jobs:
            print(f'\nTerminated {len(submitted_jobs)} probe job(s): {", ".join(submitted_jobs)}')

    failed = [r for r in results if not r[1]]
    print(f'\n{len(results) - len(failed)} passed, {len(failed)} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
