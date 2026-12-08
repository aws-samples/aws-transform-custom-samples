"""
container/entrypoint.sh appends the project path to the caller's command and
then eval's it. The path comes from the source URL or the top-level folder of
an uploaded ZIP, so it must be shell-quoted. ZIP folder names cannot be
validated by the API, so this is the control for that case.
"""
import os
import re
import subprocess

import pytest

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


DOWNLOAD = os.path.join(os.path.dirname(__file__), '..', '..', 'container', 'download-source.sh')


def _normalize_block(source_root):
    """The real directory-name normalization block from download-source.sh."""
    src = open(DOWNLOAD).read()
    start = src.index('RAW_NAME=$(cat /tmp/repo_name.txt)')
    end = src.index('log "Source code downloaded successfully')
    return (src[start:end]
            .replace('/tmp/repo_name.txt', f'{source_root}/repo_name.txt')
            .replace('"/source/', f'"{source_root}/'))


def test_hostile_zip_folder_name_cannot_inject_even_with_open_quote(tmp_path):
    """Reviewer repro: unclosed quote in command + newline/; in ZIP folder name."""
    marker = tmp_path / 'pwned'
    hostile = 'a\n;touch pwned;#'
    (tmp_path / hostile).mkdir()
    (tmp_path / 'repo_name.txt').write_text(hostile)
    script = 'log() { :; }\n' + _normalize_block(tmp_path) + f'''
        REPO_NAME=$(cat {tmp_path}/repo_name.txt)
        [[ "$REPO_NAME" =~ ^[A-Za-z0-9._-]+$ ]] || exit 3
        PROJECT_PATH="{tmp_path}/$REPO_NAME"
        COMMAND="echo atx custom def exec -n x '"
        printf -v PROJECT_PATH_QUOTED '%q' "$PROJECT_PATH"
        COMMAND="$COMMAND -p $PROJECT_PATH_QUOTED"
        eval "$COMMAND" || true
    '''
    subprocess.run(['bash', '-c', script], capture_output=True, text=True, cwd=tmp_path)
    assert not marker.exists()
    safe = (tmp_path / 'repo_name.txt').read_text().strip()
    assert re.fullmatch(r'[A-Za-z0-9._-]+', safe)
    assert (tmp_path / safe).is_dir()


@pytest.mark.parametrize('name,expected', [
    ('spring-petclinic', 'spring-petclinic'),
    ('My Project (v2)', 'My_Project__v2_'),
    ('..', 'project'),
])
def test_normalization_keeps_safe_names(tmp_path, name, expected):
    (tmp_path / name).mkdir(exist_ok=True)
    (tmp_path / 'repo_name.txt').write_text(name)
    subprocess.run(['bash', '-c', 'log() { :; }\n' + _normalize_block(tmp_path)], check=True)
    assert (tmp_path / 'repo_name.txt').read_text().strip() == expected
