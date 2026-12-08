"""
Request validation shared by the job submission Lambdas.

The container runs the submitted command through `eval` and uploads results
to `s3://$S3_BUCKET/<output>/`, so every caller-supplied field that reaches
the container is validated here before AWS Batch sees it. All checks are
allowlists: anything not matching the expected shape is rejected.
"""
import re

# AWS Batch job name rules: 1-128 chars, letters/digits/hyphen/underscore,
# starting with a letter or digit.
_JOB_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$')

# Output must stay under the per-job prefix: "transformations" followed by
# zero or more simple path segments. No "..", ".", empty segments, or
# leading slash.
OUTPUT_PREFIX = 'transformations/'
_OUTPUT_RE = re.compile(r'^transformations(/[A-Za-z0-9_-]+)*/?$')
_MAX_OUTPUT_LEN = 512

# Environment variable names: conventional upper-case shell names only.
_ENV_NAME_RE = re.compile(r'^[A-Z_][A-Z0-9_]{0,127}$')
_MAX_ENV_VALUE_LEN = 4096
_MAX_ENV_VARS = 50

# Names the platform sets or that change how the container loads code or
# credentials. Callers may not override these.
_RESERVED_ENV_PREFIXES = ('AWS_', 'ECS_', 'LD_')
_RESERVED_ENV_NAMES = frozenset({
    # Set by the deployment / read by entrypoint.sh and upload-results.sh
    'S3_BUCKET', 'SOURCE_BUCKET', 'MCP_CONFIG_KEY', 'MCP_CONFIG_PATH',
    'USING_EXPLICIT_CREDS',
    # Process / shell / runtime loader behavior
    'HOME', 'PATH', 'SHELL', 'USER', 'IFS', 'BASH_ENV', 'ENV', 'PROMPT_COMMAND',
    'PYTHONPATH', 'PYTHONSTARTUP', 'PYTHONHOME', 'NODE_OPTIONS', 'NODE_PATH',
    'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS', 'JDK_JAVA_OPTIONS', 'MAVEN_OPTS',
    'GIT_SSH_COMMAND', 'GIT_CONFIG_GLOBAL', 'GIT_EXEC_PATH',
    'JAVA_HOME', 'MAVEN_HOME', 'SDKMAN_DIR', 'PYENV_ROOT', 'NVM_DIR',
})

_DANGEROUS_COMMAND_PATTERNS = (
    '&&', '||', ';', '|', '`', '$(', '${', '\n', '\r', '>', '<',
)
_COMMAND_RE = re.compile(r'^[a-zA-Z0-9\s\-_./=:,"\'@\[\]]+$')

_ALLOWED_SOURCE_SCHEMES = ('s3://', 'https://')
_SOURCE_RE = re.compile(r'^[A-Za-z0-9._~:/?#\[\]@!&\'()*+,;=%-]+$')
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


def validate_source(source):
    """Source must be an https:// Git URL or an s3:// path."""
    if not isinstance(source, str) or not source:
        raise ValueError('source must be a non-empty string')
    if len(source) > _MAX_SOURCE_LEN or not _SOURCE_RE.match(source):
        raise ValueError('source contains invalid characters')
    if not source.startswith(_ALLOWED_SOURCE_SCHEMES):
        raise ValueError(
            'Invalid source format. Supported: https:// Git URLs '
            '(https://github.com/user/repo.git) or S3 paths (s3://bucket/path/)')
    if source.startswith('https://') and not (
            source.endswith('.git')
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
    """Caller env vars: well-formed names, not reserved, bounded values."""
    if not isinstance(environment, dict):
        raise ValueError('environment must be an object of NAME: value pairs')
    if len(environment) > _MAX_ENV_VARS:
        raise ValueError(f'environment may contain at most {_MAX_ENV_VARS} variables')
    for name, value in environment.items():
        if not _ENV_NAME_RE.match(name):
            raise ValueError(f'Invalid environment variable name: {name!r}')
        if name in _RESERVED_ENV_NAMES or name.startswith(_RESERVED_ENV_PREFIXES):
            raise ValueError(f'Environment variable {name!r} is reserved')
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError(f'Environment variable {name!r} must be a scalar')
        if len(str(value)) > _MAX_ENV_VALUE_LEN:
            raise ValueError(f'Environment variable {name!r} value is too long')
