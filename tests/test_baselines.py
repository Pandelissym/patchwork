from patchwork.eval.baselines import BM25, BaselineSolver, mentioned_paths, tokenize
from patchwork.eval.solver import RunContext, Task
from patchwork.trace import TraceWriter


def test_tokenize_splits_identifiers():
    tokens = set(tokenize("parseOption fails in shell_completion"))
    assert {"parseoption", "parse", "option", "shell_completion", "shell", "completion"} <= tokens
    assert "in" not in tokens


def test_bm25_prefers_matching_doc():
    docs = [["color", "rgb", "hex"], ["option", "parse", "flag"], ["misc"]]
    scores = BM25(docs).scores(["parse", "option"])
    assert scores.index(max(scores)) == 1


def test_mentioned_paths_matches_repo_relative_suffix():
    candidates = ["src/click/core.py", "src/click/utils.py"]
    installed = 'File "/usr/lib/python3/site-packages/click/core.py", line 10'
    assert mentioned_paths(installed, candidates) == []
    checkout = 'File "/home/me/proj/src/click/core.py", line 10'
    assert mentioned_paths(checkout, candidates) == ["src/click/core.py"]


def test_localize_ranks_relevant_file_first(tmp_path):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pkg" / "parser.py").write_text("def parse_option(raw):\n    return raw\n")
    (repo / "pkg" / "colors.py").write_text("def rgb_to_hex(r, g, b):\n    return r\n")
    (repo / "tests" / "test_parser.py").write_text("parse_option parse_option parse_option")
    task = Task(id="i", repo="a/b", number=1, title="parse_option is broken", body="")
    with TraceWriter(tmp_path / "run", "r", "i") as tw:
        ranked = BaselineSolver().localize(task, repo, RunContext(trace=tw, stage="localize"))
    assert ranked == ["pkg/parser.py", "pkg/colors.py"]  # test files are never candidates
