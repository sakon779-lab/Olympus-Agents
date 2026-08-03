"""How big a file an agent can still edit — derived, never guessed.

The limit that matters is NOT the context window (DeepSeek serves 1M and we trim against it in
core.history_trim). It is `num_predict`, the OUTPUT budget of a single reply, because the two
ways to change a file both put the file's text in the REPLY:

  - write_file + LAST_CODE_BLOCK sends the whole new file in a ```code block, and the action
    JSON must still fit AFTER it;
  - edit_file's `target_text` anchor is a JSON string, so a multi-line anchor is spent from the
    same budget and gets cut off mid-value.

PLRS-86 measured it for us: num_predict=8000 → ~24,000 characters per reply, against a
src/web/pages.py of 24,369 characters. The file was larger than everything the model was
allowed to say, so three rounds died without a single action being emitted — while the model
understood the task correctly every time.

A hardcoded line count would be wrong the moment num_predict, the model, or the language
changes. Everything here is computed from the agent's own configuration.
"""

# Measured against DeepSeek's tokenizer on this project's own content (see core.history_trim,
# which uses the same constant for the input side): Python source ≈ 3.59 chars/token, Thai prose
# ≈ 3.61, CSV ≈ 2.85. 3.0 is the conservative floor — it UNDERSTATES how many characters fit,
# which is the safe direction for a ceiling.
CHARS_PER_TOKEN = 3.0

# The reply must also carry the action JSON, the reasoning before it, and the code-fence
# markers. Half the budget for the file itself is deliberately pessimistic: a file at exactly
# the limit is one that can be rewritten and NOTHING else, which is not a workable margin.
FILE_SHARE_OF_REPLY = 0.5

# Python in this project averages ~37 characters per line (measured across src/ and tests/).
AVG_CHARS_PER_LINE = 37


def max_editable_chars(agent_name: str = None) -> int:
    """Largest file (in characters) an agent can still rewrite in one reply."""
    try:
        from core.config import settings
        num_predict = settings.get_llm_config(agent_name)["num_predict"]
    except Exception:
        num_predict = 8000
    return int(num_predict * CHARS_PER_TOKEN * FILE_SHARE_OF_REPLY)


def max_editable_lines(agent_name: str = None) -> int:
    """The same ceiling expressed in lines — what a card or a lint rule talks about."""
    return int(max_editable_chars(agent_name) / AVG_CHARS_PER_LINE)


def too_big_to_edit(char_count: int, agent_name: str = None) -> bool:
    return char_count > max_editable_chars(agent_name)
