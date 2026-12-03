import pytest

from patchwork.loops import LoopDetected, LoopDetector


def test_repeated_identical_calls_trip_the_detector():
    d = LoopDetector(max_repeat=3)
    d.observe_call("read_file", {"path": "a.py"})
    d.observe_call("read_file", {"path": "b.py"})
    d.observe_call("read_file", {"path": "a.py"})
    with pytest.raises(LoopDetected) as exc:
        d.observe_call("read_file", {"path": "a.py"})
    assert exc.value.kind == "repeat"


def test_argument_order_does_not_hide_a_repeat():
    d = LoopDetector(max_repeat=2)
    d.observe_call("search", {"pattern": "x", "path": "src"})
    with pytest.raises(LoopDetected):
        d.observe_call("search", {"path": "src", "pattern": "x"})


def test_an_edit_in_between_resets_the_repeat_count():
    d = LoopDetector(max_repeat=2)
    d.observe_call("run_tests", {}, test_output="1 failed")
    d.observe_write("src/a.py", "x = 1\n", "x = 2\n")
    d.observe_call("run_tests", {}, test_output="1 failed")  # same call, but code changed


def test_edits_that_undo_each_other():
    d = LoopDetector(max_undos=2)
    d.observe_write("a.py", "one\n", "two\n")
    d.observe_write("a.py", "two\n", "one\n")  # back to the original: undo 1
    with pytest.raises(LoopDetected) as exc:
        d.observe_write("a.py", "one\n", "two\n")  # back to an earlier state again: undo 2
    assert exc.value.kind == "undo"


def test_a_single_revert_is_tolerated():
    d = LoopDetector(max_undos=2)
    d.observe_write("a.py", "one\n", "two\n")
    d.observe_write("a.py", "two\n", "one\n")
    d.observe_write("a.py", "one\n", "three\n")


def test_progress_forward_is_not_an_undo():
    d = LoopDetector(max_undos=1)
    for n in range(5):
        d.observe_write("a.py", f"v{n}\n", f"v{n + 1}\n")


def test_no_progress_across_many_reads():
    d = LoopDetector(no_progress_steps=5, max_repeat=99)
    for n in range(4):
        d.observe_call("read_file", {"path": f"f{n}.py"})
    with pytest.raises(LoopDetected) as exc:
        d.observe_call("read_file", {"path": "f4.py"})
    assert exc.value.kind == "no_progress"


def test_a_changed_test_result_counts_as_progress():
    d = LoopDetector(no_progress_steps=3, max_repeat=99)
    for n in range(10):
        d.observe_call("run_tests", {"path": f"t{n}"}, test_output=f"{n} failed in 0.{n}s")
        d.observe_call("read_file", {"path": f"f{n}"})


def test_timings_in_test_output_are_ignored():
    d = LoopDetector(no_progress_steps=3, max_repeat=99)
    d.observe_call("run_tests", {"path": "a"}, test_output="1 failed in 0.10s")
    d.observe_call("run_tests", {"path": "b"}, test_output="1 failed in 0.52s")
    d.observe_call("run_tests", {"path": "c"}, test_output="1 failed in 1.30s")
    with pytest.raises(LoopDetected):
        d.observe_call("run_tests", {"path": "d"}, test_output="1 failed in 2.00s")


def test_reset_progress_gives_the_next_stage_fresh_patience():
    d = LoopDetector(no_progress_steps=3, max_repeat=99)
    d.observe_call("read_file", {"path": "a"})
    d.observe_call("read_file", {"path": "b"})
    d.reset_progress()
    d.observe_call("read_file", {"path": "c"})
    d.observe_call("read_file", {"path": "d"})
