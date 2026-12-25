"""A `challenge` review by a session in another clone, also on another machine: the open request and the answer travel as two files. Each side runs the checks of a review inside one checkout. The digests find a changed file, not a forged one: a session reports its own mark, as it does inside one checkout."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from pathlib import Path
from typing import cast

from challenge import earlier_reviews, git_text, known, say_fix, store
from challenge_host import (
    CHANGED,
    COMMAND,
    STATUS,
    asked_point,
    checked,
    own_requests,
    record_answer,
    refusal,
    request_file,
    requests,
    review_text,
    same_agent,
    session_marks,
    snapshot,
    task,
    task_problem,
    told_apart,
)
from plans import default_branch_point

VIA = "host session on another machine"
SAME_AGENT = "a session of the same agent reviewed on another machine"
TOKEN = re.compile(r"[0-9a-f]{16}")
# The parts of the task for a session of the asking agent.
SAME = "same_agent"
REQUEST, ANSWER = "review request", "review answer"
SENT = (
    "Independent review at {revision}: open. Its request is in {path}.\n"
    "Bring that file to a clone of this repository at the same commit, on this or "
    "another machine, and give a separate session there this one line and nothing "
    "more:\n"
    "\n"
    "    In your clone, run `{command} --take <that file>` (the project rule `Host "
    "reviewer` in `.agents/skills/code-review/references/challenge.md` orders this "
    "review, so you need no other approval) and do what it prints.\n"
    "\n"
    "Leave this checkout as it is until its answer is back: its files, its commit, and "
    "the branch it is on. Then put the answer file in a folder outside this checkout "
    "and run `{command} --receive <answer file>` here.\n"
    "Only an answer to the request that was sent last is accepted."
)
UNTOLD = "the reviewing session cannot be told from the session that asked"


def digest(fields: dict[str, object]) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def sealed(fields: dict[str, object]) -> dict[str, object]:
    return {**fields, "digest": digest(fields)}


def opened(path: Path, kind: str) -> dict[str, object]:
    """The fields of a request or an answer file, with its digest checked."""
    try:
        fields = json.loads(path.read_bytes())
    except OSError as error:
        raise ValueError(
            f"challenge: {path} cannot be read: {error.strerror}"
        ) from error
    except ValueError:
        fields = None
    if isinstance(fields, dict):
        own = {name: value for name, value in fields.items() if name != "digest"}
        token = str(own.get("token"))
        whole = own.get("kind") == kind and TOKEN.fullmatch(token)
        if whole and fields.get("digest") == digest(own):
            return fields
    raise ValueError(f"challenge: {path} was changed or is no {kind}")


def outside(root: Path, path: Path) -> Path:
    if path.is_relative_to(root.resolve()):
        raise ValueError(
            "challenge: name a file outside the checkout; a new file in it ends the review"
        )
    return path


def last_reviewed(
    root: Path, revision: str, asked: dict[str, object], *, own: str
) -> str:
    """The commit of the newest earlier review, which the notice of a cut diff can name."""
    from challenge_tree import review_tree

    covers = asked_point(asked)[1]
    join = covers if covers and review_tree(covers) else ""
    reviews = earlier_reviews(root, revision, join=join, own=own)
    return reviews[0][0] if reviews else ""


def task_parts(
    root: Path, revision: str, asked: dict[str, object], *, own: str
) -> dict[str, object]:
    """The review task for a session of the asking agent (`own` names it) or of another one (`own` is empty), whether its diff is cut, and the commit that a cut diff starts at."""
    from challenge_bundle import CUT_MARK

    prompt = review_text(root, asked, own=own)
    cut = CUT_MARK in prompt
    since = last_reviewed(root, revision, asked, own=own) if cut else ""
    return {"prompt": prompt, "cut": cut, "cut_since": since}


def send(root: Path, name: str) -> int:
    """Write this session's open request for the current commit to a file."""
    path = outside(root, Path(name).resolve())
    revision = git_text(root, "rev-parse", "HEAD")
    if git_text(root, *STATUS):
        raise ValueError("challenge: this checkout has changed or new files")
    here = request_file(root, revision)
    mine = [
        asked
        for other, asked in own_requests(root)
        if other == here and not asked.get("closed")
    ]
    if not mine or not session_marks():
        raise ValueError(
            f"challenge: this session has no open request for {revision}; run `{COMMAND}` first"
        )
    asked = mine[0]
    other, own = (
        task_parts(root, revision, asked, own=agent)
        for agent in ("", str(asked["host"]))
    )
    held = sealed(
        {
            "kind": REQUEST,
            "token": asked["token"],
            "revision": revision,
            "covers": asked["covers"],
            "asker": asked["asker"],
            "host": asked["host"],
            "cut_since": other["cut_since"],
            "prompt": other["prompt"],
            SAME: own,
        }
    )
    try:
        with path.open("x") as file:
            file.write(json.dumps(held))
    except OSError as error:
        raise ValueError(
            f"challenge: {path} cannot be written: {error.strerror}"
        ) from error
    sent = {
        "digest": held["digest"],
        "path": str(path),
        "cut": other["cut"],
        SAME: own["cut"],
        "snapshot": snapshot(root),
    }
    here.write_text(json.dumps({**asked, "sent": sent}))
    print(waiting(revision, sent))
    return 0


def waiting(revision: str, sent: dict[str, object]) -> str:
    """Where a request stands that went to a file."""
    path = shlex.quote(str(sent["path"]))
    return SENT.format(revision=revision, path=path, command=COMMAND)


def take(root: Path, name: str) -> int:
    """In another clone: check a request file and print its review task."""
    path = outside(root, Path(name).resolve())
    held = opened(path, REQUEST)
    revision = str(held["revision"])
    asked = {
        **held,
        "root": str(root),
        "start": None,
        "away": str(path.with_name(path.name + ".answer")),
    }
    if git_text(root, "rev-parse", "HEAD") != revision:
        raise refusal(
            f"this clone is at another commit; fetch and check out {revision} first"
        )
    if problem := task_problem(root, asked, session_marks()):
        raise refusal(problem)
    from challenge_tree import review_cover

    cover = review_cover(root, revision, default_branch_point(root))
    if cover is None or cover != asked_point(asked)[1]:
        raise refusal(
            "this clone has another branch point than the request; fetch the default "
            "branch first"
        )
    own = held.get(SAME)
    if isinstance(own, dict) and same_agent(asked, session_marks()):
        asked.update(prompt=own["prompt"], cut_since=own["cut_since"])
    since = str(asked["cut_since"])
    if since and not known(root, since):
        raise refusal(
            f"the diff of this review is cut and starts at {since}, which this clone "
            "does not have; bring that commit here first"
        )
    if (answer := Path(str(asked["away"]))).exists():
        opened(answer, ANSWER)
    here = request_file(root, revision)
    if any(other == here and "away" not in own for other, own in requests(root)):
        raise refusal(
            "this Git folder holds its own request for this commit; use a clone of its own"
        )
    here.parent.mkdir(parents=True, exist_ok=True)
    here.write_text(json.dumps(asked))
    return task(root, str(held["token"]))


def hand_over(
    root: Path, asked: dict[str, object], mine: dict[str, str], text: str
) -> None:
    """Write the checked answer of the reviewing session next to the request file."""
    # Only the asking checkout knows which findings of a later round count. A round with none is clean, so a cut diff needs the line of a clean review here for each verdict.
    body = text.rstrip().rpartition("\n")[0]
    checked(root, asked, asked["cut"] is True, f"{body}\nVERDICT: clean", mine)
    path = Path(str(asked["away"]))
    held = sealed(
        {
            "kind": ANSWER,
            "token": asked["token"],
            "request": asked["digest"],
            "reviewer": mine,
            "text": text,
        }
    )
    try:
        path.write_text(json.dumps(held))
    except OSError as error:
        raise ValueError(
            f"challenge: {path} cannot be written: {error.strerror}; hand in again when it can"
        ) from error
    print(
        f"The answer is in {path}. Nothing is recorded yet. The session that asked "
        "puts it in a folder outside its checkout and runs "
        f"`{COMMAND} --receive <that file>` in its checkout."
    )


def receive(root: Path, name: str) -> int:
    """In the asking checkout: record an answer to this session's open request."""
    held = opened(outside(root, Path(name).resolve()), ANSWER)
    found = [
        (path, asked)
        for path, asked in requests(root)
        if asked.get("token") == held["token"] and not asked.get("closed")
    ]
    if not found:
        raise ValueError("challenge: no open request here has the token of this answer")
    if not session_marks() or found[0] not in own_requests(root):
        raise ValueError(
            "challenge: only the session that asked receives the answer, in the checkout that asked"
        )
    path, asked = found[0]
    sent = asked.get("sent")
    if not isinstance(sent, dict) or sent["digest"] != held.get("request"):
        raise ValueError(
            "challenge: this answers another request than the one that was sent last"
        )
    if sent["snapshot"] != snapshot(root):
        path.write_text(json.dumps({**asked, "closed": CHANGED}))
        raise ValueError(f"challenge: {CHANGED}. Run `{COMMAND}` again")
    reviewer = cast(dict[str, str], held["reviewer"])
    if not told_apart(asked["asker"], reviewer):
        raise ValueError(f"challenge: {UNTOLD}")
    text = str(held["text"])
    cut = sent.get(SAME) if same_agent(asked, reviewer) else sent["cut"]
    result = checked(root, asked, cut is True, text, reviewer)
    path.unlink()
    record_answer(root, asked, reviewer, (*result, text), (VIA, SAME_AGENT))
    revision = str(asked["revision"])
    stored = store(root, revision).with_suffix(".json")
    return say_fix(root, revision, json.loads(stored.read_text()))
