"""SEC User-Agent from the SEC_USER_AGENT environment variable (a GitHub Actions secret). Never printed or committed.
Only ever sent to sec.gov hosts.
"""
import os, re


def sec_user_agent() -> str:
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua:
        raise RuntimeError("SEC_USER_AGENT is not set")
    return ua


def assert_sec_host(url: str) -> None:
    host = re.match(r"https://([^/]+)/", url)
    if not host or not (host.group(1) == "sec.gov" or host.group(1).endswith(".sec.gov")):
        raise ValueError("SEC User-Agent may only be sent to sec.gov")
