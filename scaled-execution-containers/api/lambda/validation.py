"""
Request validation shared by the job submission Lambdas.

The container runs the submitted command through `eval` and uploads results
to `s3://$S3_BUCKET/<output>/`, so the job fields that reach the container
(command, source, jobName, output, environment) are validated here before
AWS Batch sees them. All checks are allowlists. Not covered: the MCP config
set via POST /mcp-config, which defines commands every job will launch.
"""
import re
import shlex

# AWS Batch job name rules: 1-128 chars, letters/digits/hyphen/underscore,
# starting with a letter or digit.
_JOB_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$')

# Output must stay under the transformations/ prefix: "transformations"
# followed by zero or more simple path segments. No "..", ".", empty
# segments, or leading slash. (Callers in the account share this prefix;
# it does not isolate one job's results from another's.)
OUTPUT_PREFIX = 'transformations/'
_OUTPUT_RE = re.compile(r'^transformations(/[A-Za-z0-9_-]+)*/?$')
_MAX_OUTPUT_LEN = 512

# Environment variables: allowlist only. A denylist cannot keep up with
# every variable git, curl, pip, npm, mvn, the JVM or the shell will act on
# (GIT_CONFIG_*, GIT_ASKPASS, *_PROXY, PERL5OPT, ...), so callers may set
# only these names or names under the CUSTOM_ / APP_ prefixes.
ALLOWED_ENV_NAMES = frozenset({
    'ATX_SHELL_TIMEOUT', 'GIT_USER_EMAIL', 'GIT_USER_NAME',
    'JAVA_VERSION', 'PYTHON_VERSION', 'NODE_VERSION',
})
ALLOWED_ENV_PREFIXES = ('CUSTOM_', 'APP_')
_ENV_NAME_RE = re.compile(r'^[A-Z][A-Z0-9_]{0,127}$')
_MAX_ENV_VALUE_LEN = 4096
_MAX_ENV_VARS = 50

_DANGEROUS_COMMAND_PATTERNS = (
    '&&', '||', ';', '|', '`', '$(', '${', '\n', '\r', '>', '<',
)
_COMMAND_RE = re.compile(r'^[a-zA-Z0-9\s\-_./=:,"\'@\[\]]+$')

_ALLOWED_SOURCE_SCHEMES = ('s3://', 'https://')
# Characters a Git/S3 URL needs; no shell metacharacters. The clone
# directory name is derived from this URL inside the container.
_SOURCE_RE = re.compile(r'^[A-Za-z0-9._~:/@%+=-]+$')
_MAX_SOURCE_LEN = 2048


def validate_command(command):
    """Command must be an `atx` invocation with no shell operators."""
    if not isinstance(command, str) or not command.strip():
        raise ValueError('command must be a non-empty string')
    command = command.strip()
    if command != 'atx' and not command.startswith('atx '):
        raise ValueError("Command must start with 'atx'")
    for pattern in _DANGEROUS_COMMAND_PATTERNS:
        if pattern in command:
            raise ValueError(f'Command contains dangerous pattern: {pattern!r}')
    if not _COMMAND_RE.match(command):
        raise ValueError('Command contains invalid characters')
    # The container appends "-p <path>" and eval's the result; an unclosed
    # quote would swallow that suffix and change how it is parsed.
    try:
        shlex.split(command)
    except ValueError:
        raise ValueError('Command has unbalanced quotes')


def validate_source(source, source_bucket=None):
    """Source must be an https:// Git URL or an s3:// path in the source bucket."""
    if not isinstance(source, str) or not source:
        raise ValueError('source must be a non-empty string')
    if len(source) > _MAX_SOURCE_LEN or not _SOURCE_RE.match(source):
        raise ValueError('source contains invalid characters')
    if not source.startswith(_ALLOWED_SOURCE_SCHEMES):
        raise ValueError(
            'Invalid source format. Supported: https:// Git URLs '
            '(https://github.com/user/repo.git) or S3 paths (s3://bucket/path/)')
    if source.startswith('s3://'):
        # Fail closed if the deployment did not configure SOURCE_BUCKET
        if not source_bucket or not source.startswith(f's3://{source_bucket}/'):
            raise ValueError(f's3:// sources must be in the source bucket (s3://{source_bucket or "<unset>"}/...)')
        if '/../' in source or source.endswith('/..'):
            raise ValueError('source contains invalid path segments')
    elif not (source.endswith('.git')
              or source.startswith(('https://github.com/', 'https://gitlab.com/',
                                    'https://bitbucket.org/'))):
        raise ValueError('https:// sources must be Git repositories')


def validate_job_name(job_name):
    if not isinstance(job_name, str) or not _JOB_NAME_RE.match(job_name):
        raise ValueError(
            'jobName must be 1-128 letters, digits, hyphens or underscores, '
            'starting with a letter or digit')


def sanitize_job_name(raw):
    """Turn an auto-derived name into a valid Batch job name."""
    name = re.sub(r'[^A-Za-z0-9_-]', '-', raw or '').strip('-_')[:128]
    return name if name else 'job'


def validate_output(output):
    """Output prefix must stay under transformations/ in the output bucket."""
    if (not isinstance(output, str) or len(output) > _MAX_OUTPUT_LEN
            or not _OUTPUT_RE.match(output)):
        raise ValueError(
            f"output must be a path under '{OUTPUT_PREFIX}' using letters, "
            "digits, hyphens and underscores (e.g. 'transformations/team-a/')")


def validate_environment(environment):
    """Caller env vars: allowlisted names only, bounded scalar values."""
    if not isinstance(environment, dict):
        raise ValueError('environment must be an object of NAME: value pairs')
    if len(environment) > _MAX_ENV_VARS:
        raise ValueError(f'environment may contain at most {_MAX_ENV_VARS} variables')
    for name, value in environment.items():
        if not isinstance(name, str) or not _ENV_NAME_RE.match(name):
            raise ValueError(f'Invalid environment variable name: {name!r}')
        if name not in ALLOWED_ENV_NAMES and not name.startswith(ALLOWED_ENV_PREFIXES):
            raise ValueError(
                f'Environment variable {name!r} is not allowed. Use one of '
                f'{sorted(ALLOWED_ENV_NAMES)} or a CUSTOM_/APP_ prefix')
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError(f'Environment variable {name!r} must be a scalar')
        if len(str(value)) > _MAX_ENV_VALUE_LEN:
            raise ValueError(f'Environment variable {name!r} value is too long')


def sanitize_upload_filename(filename):
    """Reduce an upload filename to a safe S3 key segment ending in .zip."""
    base = filename.replace('\\', '/').rsplit('/', 1)[-1]
    stem = base[:-4] if base.lower().endswith('.zip') else base
    stem = re.sub(r'[^A-Za-z0-9._-]', '_', stem).strip('.')[:200]
    return f"{stem or 'upload'}.zip"
