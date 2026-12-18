from uuid import uuid4

from eneo.files import file_home_fill
from eneo.files.file_home import FileHomeFill, FileHomeUnresolved


def test_unresolved_count_is_distinct_beyond_sample_limit(monkeypatch):
    monkeypatch.setattr(file_home_fill, "UNRESOLVED_LISTED", 1)
    progress = file_home_fill.FillProgress()
    first, second = uuid4(), uuid4()
    batch = FileHomeFill(
        placed=0,
        next_after=None,
        unresolved=dict.fromkeys([first, second], FileHomeUnresolved.SEVERAL_SPACES),
    )
    progress.note_unresolved(batch)
    progress.note_unresolved(batch)

    assert progress.unresolved_total == 2
    assert progress.unresolved == {first: "several_spaces"}
