"""
container/entrypoint.sh appends the project path to the caller's command and
then eval's it. The path comes from the source URL or the top-level folder of
an uploaded ZIP, so it must be shell-quoted. ZIP folder names cannot be
validated by the API, so this is the control for that case.
"""
import os
import re
import subprocess

ENTRYPOINT = os.path.join(os.path.dirname(__file__), '..', '..', 'container', 'entrypoint.sh')


def test_entrypoint_quotes_project_path_before_eval():
    src = open(ENTRYPOINT).read()
    assert re.search(r"printf -v PROJECT_PATH_QUOTED '%q' \"\$PROJECT_PATH\"", src)
    assert 'COMMAND="$COMMAND -p $PROJECT_PATH_QUOTED"' in src
    assert 'COMMAND="$COMMAND -p $PROJECT_PATH"' not in src


def test_quoted_project_path_does_not_execute(tmp_path):
    """Same construct as entrypoint.sh, run under bash with a hostile name."""
    marker = tmp_path / 'pwned'
    script = f'''
        PROJECT_PATH='/source/r;touch {marker};'
        COMMAND="echo atx custom def exec"
        printf -v PROJECT_PATH_QUOTED '%q' "$PROJECT_PATH"
        COMMAND="$COMMAND -p $PROJECT_PATH_QUOTED"
        eval "$COMMAND"
    '''
    out = subprocess.run(['bash', '-c', script], capture_output=True, text=True, check=True)
    assert not marker.exists()
    assert out.stdout.strip() == f'atx custom def exec -p /source/r;touch {marker};'
