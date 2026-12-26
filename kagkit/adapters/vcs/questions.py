"""Everything a KB needs that only the user of this machine can accept, found before anything is fetched."""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from contextvars import copy_context
from pathlib import Path

from kagkit.adapters.vcs.git_env import question_about
from kagkit.adapters.vcs.inside import KB_FOLDERS, kb_link_question
from kagkit.adapters.vcs.trust import Question, how_to_accept, is_trusted, lesson_fact, may_read, outside_fact, spelled, trust_file, written_by_others

_AT_ONCE = 8


def linked_folders(kb_dir: Path) -> list[Question]:
    """Folders of the KB that lie elsewhere. Until they are accepted nothing in the KB is read."""
    return [q for name in KB_FOLDERS if (q := kb_link_question(kb_dir, name))]


def open_questions(
    kb_dir: Path, sources: Iterable[Path], packs: Iterable[Path] = (), git: bool = True, lessons: Iterable[Path] = (),
) -> list[Question]:
    """Each once. Only settings are read here: git starts nothing for them, and no server is asked. `lessons`: files of lessons, for
    which git is never started, so its settings are no question there."""
    kb, sources = kb_dir.resolve(), list(sources)
    found = [*(_outside(kb, place) for place in (*packs, *sources)), *(_of_lessons(kb, place) for place in lessons)]
    if git:
        folders = list(dict.fromkeys(_folder(place) for place in (kb, *sources)))
        found.append(question_about(folders[0]))  # alone: it shows which settings files of the user there are, for the proof of the others
        found += _of_each(folders[1:])
    return list({(q.folder, q.facts): q for q in found if q}.values())


def _of_each(folders: Sequence[Path]) -> list[Question | None]:
    """Those of one repository one after the other, for they share a look; different repositories at the same time."""
    from concurrent.futures import ThreadPoolExecutor

    together: dict[Path, list[Path]] = {}
    for folder in folders:
        top = next((above for above in (folder, *folder.parents) if os.path.lexists(above / ".git")), folder)
        together.setdefault(top, []).append(folder)

    def ask(mine: list[Path]) -> list[Question | None]:
        return [question_about(folder) for folder in mine]

    if len(together) < 2:
        return ask(list(folders))
    with ThreadPoolExecutor(min(_AT_ONCE, len(together))) as pool:  # a thread needs the facts of this command
        jobs = [pool.submit(copy_context().run, ask, mine) for mine in together.values()]
        return [question for job in jobs for question in job.result()]


def _outside(kb: Path, place: Path) -> Question | None:
    if may_read(kb, place) or _is_nowhere(place):
        return None
    real, named = place.resolve(), Path(os.path.abspath(place))
    link = f" (the knowledge base says {spelled(named)}, which leads there)" if named != real else ""
    return Question(real, tuple(outside_fact(kb)), (
        f"the knowledge base names places outside its own repository: {spelled(real)}{link}. Its text is copied into "
        "the knowledge base. If someone else gave you the knowledge base, look at the folder first."
    ))


def _of_lessons(kb: Path, place: Path) -> Question | None:
    """Asked wherever the file lies, in the repository of the knowledge base too: that may have come from somebody else."""
    real = place.resolve()
    if _is_nowhere(place) or is_trusted(real, lesson_fact(kb)):
        return None
    return Question(real, tuple(lesson_fact(kb)), (
        f"the knowledge base reads lessons from {spelled(real)}, and an AI follows what stands there. Whoever can write that file tells the AI "
        "on this machine how to work. Look at it first."
    ))


def _is_nowhere(place: Path) -> bool:
    """Nothing stands there, so nothing can be read or accepted. One that this user may not look at is not known to be away."""
    try:
        os.stat(place)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        pass
    return False


def _folder(place: Path) -> Path:
    """The nearest folder that can be seen. Below a closed one nothing is read, so there is nothing to ask about."""
    place = place.resolve()
    while not os.path.isdir(place):  # unlike Path.is_dir it does not stop at a closed folder above
        place = place.parent
    return place


def refusal(kb_dir: Path, questions: Sequence[Question]) -> str:
    """One message for all of them: the command first, the lines to paste second."""
    many = "1 thing" if len(questions) == 1 else f"{len(questions)} things"
    return "\n".join((
        f"the knowledge base {spelled(kb_dir.resolve())} needs {many} that you have not accepted on this machine yet. "
        "Nothing was fetched.",
        how_to_accept(kb_dir),
        f"Or add the line below each one you accept to {trust_file()} yourself:",
        *(f"- {q.why}\n  {q.line or q.UNSHOWABLE}" for q in questions),
        *([f"But {closed}"] if (closed := written_by_others()) else []),
    ))
