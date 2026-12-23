"""Long logs keep their head, tail and the lines around errors."""

import pytest

from devops_copilot import config, files, logtext


def noise(n, start=0):
    return [
        f"2026-12-22T10:00:00.0000000Z downloading package number {i} of the build" for i in range(start, start + n)
    ]


def test_final_error_of_a_long_log_survives_upload():
    log = "\n".join([*noise(5000), "npm ERR! code ERESOLVE", "##[error]Process completed with exit code 1."])
    assert len(log) > config.MAX_FILE_CHARS
    result = files.extract("build.log", log.encode())
    assert result.truncated and result.chars == len(log)
    assert "npm ERR! code ERESOLVE" in result.text and "exit code 1" in result.text
    assert result.text.startswith(noise(1)[0])
    assert len(result.text) <= config.MAX_FILE_CHARS


def test_error_in_the_middle_keeps_its_context_and_omissions_are_counted():
    lines = [
        *noise(3000),
        "Step 7/9 : RUN make",
        "make: *** [Makefile:12: all] Error 2",
        "hint: see above",
        *noise(3000, 3000),
    ]
    out = logtext.condense("\n".join(lines), 20_000)
    assert len(out) <= 20_000
    for wanted in ("Step 7/9 : RUN make", "make: *** [Makefile:12: all] Error 2", "hint: see above"):
        assert wanted in out
    kept = [line for line in out.split("\n") if not logtext.OMITTED_RE.match(line)]
    omitted = sum(int(m.group(1)) for line in out.split("\n") if (m := logtext.OMITTED_RE.match(line)))
    assert omitted > 0 and len(kept) + omitted == len(lines)  # every line is either kept or counted


def test_repeated_errors_do_not_crowd_out_a_different_one():
    lines = [f"error: retry {i} failed" for i in range(4000)]
    lines[2000] = "fatal: could not read Username for 'https://github.com'"
    assert "could not read Username" in logtext.condense("\n".join(lines), 10_000)


@pytest.mark.parametrize("limit", [500, 2_000, 60_000])
def test_limit_holds_for_odd_shapes(limit):
    for text in ("x" * 200_000, "error " * 40_000, "\n" * 200_000, "error: a\n" * 30_000):
        assert len(logtext.condense(text, limit)) <= limit


def test_short_text_is_untouched():
    assert logtext.condense("error: a\nb", 100) == "error: a\nb"


def test_a_txt_file_that_is_a_log_is_treated_as_one_but_prose_is_not(monkeypatch):
    monkeypatch.setattr(config, "MAX_FILE_CHARS", 3000)
    log = "\n".join([*noise(200), "##[error]boom"])
    assert "##[error]boom" in files.extract("job.txt", log.encode()).text
    prose = "word " * 2000 + "THE END"
    assert "THE END" not in files.extract("essay.txt", prose.encode()).text


def test_prompt_note_describes_a_shortened_log():
    text = logtext.condense("\n".join([*noise(500), "error: x"]), 3000)
    entry = {"name": "a.log", "kind": "text", "text": text, "chars": 40_000, "truncated": True}
    rendered = files.render_for_prompt([entry])
    assert "omitted parts are marked" in rendered and "only the first" not in rendered
