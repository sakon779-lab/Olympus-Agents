"""The one shape of a Jira issue key, for every place that has to find or check one.

It used to be the literal `[A-Z]+-\\d+` copy-pasted into ~24 places, which only accepts letters
before the dash. Jira project keys may contain digits after the first letter (SOB2), so
"Implement SOB2-4" matched nothing — and the cost of no match is silent, not an error: no issue
key means TARGET_REPO_URL falls back to DEV_REPO_URL (the PLRS repo) and the agent goes to work
in the wrong project. One constant here, so the next project key cannot be fixed in one place
and forgotten in twenty.

Kept dependency-free on purpose: the gateway container, run_engine and the merge watcher import
it too, and none of them should pull in settings just to read a ticket key.
"""
import re

# first character a letter, then letters or digits (Jira's own project-key rule), dash, number
TICKET_KEY = r"[A-Z][A-Z0-9]*-\d+"
TICKET_KEY_RE = re.compile(TICKET_KEY)
