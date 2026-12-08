import * as cdk from 'aws-cdk-lib';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Template, Match } from 'aws-cdk-lib/assertions';
import { ApiStack } from '../lib/api-stack';

const ACCOUNT = '111111111111';
const REGION = 'us-east-1';

function synthApi(): Template {
  const app = new cdk.App();
  const env = { account: ACCOUNT, region: REGION };
  const deps = new cdk.Stack(app, 'Deps', { env });
  const stack = new ApiStack(app, 'AtxApiStack', {
    env,
    jobQueueName: 'atx-job-queue',
    jobDefinitionName: 'atx-transform-job',
    outputBucket: s3.Bucket.fromBucketName(deps, 'Out', 'atx-output-bucket'),
    sourceBucket: s3.Bucket.fromBucketName(deps, 'Src', 'atx-source-bucket'),
  });
  return Template.fromStack(stack);
}

describe('AtxApiStack security posture', () => {
  const template = synthApi();

  test('every non-OPTIONS method requires IAM (SigV4) auth', () => {
    const methods = template.findResources('AWS::ApiGateway::Method');
    const nonPreflight = Object.entries(methods).filter(
      ([, m]: [string, any]) => m.Properties.HttpMethod !== 'OPTIONS',
    );
    expect(nonPreflight.length).toBeGreaterThanOrEqual(10);
    for (const [id, m] of nonPreflight as [string, any][]) {
      expect({ id, auth: m.Properties.AuthorizationType }).toEqual({ id, auth: 'AWS_IAM' });
    }
  });

  test('REST API has a resource policy restricting callers to the deploying account', () => {
    template.hasResourceProperties('AWS::ApiGateway::RestApi', {
      Policy: {
        Statement: Match.arrayWith([
          Match.objectLike({
            Effect: 'Allow',
            Action: 'execute-api:Invoke',
            Principal: { AWS: Match.anyValue() },
          }),
          Match.objectLike({
            Effect: 'Deny',
            Action: 'execute-api:Invoke',
            Principal: { AWS: '*' },
            Condition: { StringNotEquals: { 'aws:PrincipalAccount': ACCOUNT } },
          }),
        ]),
      },
    });
  });

  test('resource policy never grants an unconditioned public Allow', () => {
    const apis = template.findResources('AWS::ApiGateway::RestApi');
    for (const api of Object.values(apis) as any[]) {
      for (const st of api.Properties.Policy?.Statement ?? []) {
        if (st.Effect !== 'Allow') continue;
        const p = st.Principal;
        const isPublic = p === '*' || p?.AWS === '*';
        expect(isPublic && !st.Condition).toBe(false);
      }
    }
  });

  test('full request/response body logging is disabled', () => {
    template.hasResourceProperties('AWS::ApiGateway::Stage', {
      MethodSettings: Match.arrayWith([
        Match.objectLike({ DataTraceEnabled: false }),
      ]),
    });
  });
});
