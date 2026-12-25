import sqlite3
import stat
from pathlib import Path

import pytest

from inbox_guard import database
from inbox_guard.database import MOVING, MOVING_ON, Database, State
from inbox_guard.decision import Decision, Verdict

# Read before conftest.py replaces them
REAL_FOLDER = database.FOLDER
survive_power_cuts = Database._survive_power_cuts
JUNK = Decision(Verdict.FILTER, "a reason")


@pytest.fixture
def db():
    opened = Database()
    yield opened
    opened.close()


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_it_is_outside_the_repo():
    assert Path("~/Library/Application Support/inbox-guard") == REAL_FOLDER


def test_only_the_user_can_read_it(tmp_path):
    folder = tmp_path / "parent" / "app"
    Database(folder).close()
    folder.chmod(0o755)
    (folder / database.FILE).chmod(0o644)  # as if somebody had changed it
    db = Database(folder)
    db._db.execute("BEGIN IMMEDIATE")
    db._db.execute("INSERT INTO settings VALUES ('a', 'b')")
    files = {file.name: mode(file) for file in folder.iterdir()}
    db.close()
    assert mode(folder) == 0o700
    assert database.FILE + "-journal" in files
    assert set(files.values()) == {0o600}


def test_a_commit_is_on_the_disk_before_the_app_goes_on(monkeypatch, tmp_path):
    monkeypatch.setattr(Database, "_survive_power_cuts", survive_power_cuts)
    db = Database()

    def pragma(name):
        return db._db.execute(f"PRAGMA {name}").fetchone()[0]

    modes = [pragma(name) for name in ("journal_mode", "synchronous", "fullfsync")]
    assert modes == ["truncate", 2, 1]

    class Refuses(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql == "PRAGMA journal_mode = TRUNCATE":
                sql = "PRAGMA journal_mode"
            return super().execute(sql, *args)

    db._db.close()
    db._db = sqlite3.connect(tmp_path / "other", factory=Refuses)
    with pytest.raises(sqlite3.OperationalError):
        db._survive_power_cuts()
    db.close()


@pytest.mark.parametrize("version", [0, database.VERSION + 1, -1])
def test_a_file_from_another_version_is_refused_unchanged(db, version):
    db.add_new(["m1"], "1")
    db._db.execute("PRAGMA journal_mode = WAL")
    db._db.execute(f"PRAGMA user_version = {version}")
    db.close()
    before = (database.FOLDER / database.FILE).read_bytes()
    with pytest.raises(database.WrongVersion, match="another version of the app"):
        Database()
    assert (database.FOLDER / database.FILE).read_bytes() == before


def test_only_one_round_at_a_time(db):
    other = Database()
    with db.round_lock() as mine, other.round_lock() as also_mine:
        assert mine and not also_mine
    with other.round_lock() as mine:
        assert mine
    other.close()


def test_it_remembers_after_a_restart(db):
    db.add_new(["m1"], "7")
    db.leave("m1", JUNK)
    db.add_address("kept", " Ana@Example.com ")
    again = Database()
    assert again.cursor() == "7"
    assert again.get("m1") == db.get("m1")
    assert again.get("m1").state is State.LEFT
    assert again.lists().kept == {"ana@example.com"}
    again.close()


def test_a_known_message_is_not_reset(db):
    db.add_new(["m1"], "1")
    db.leave("m1", JUNK)
    db.add_new(["m1", "m2"], "2")
    assert db.get("m1").state is State.LEFT
    assert db.last_judged() == ["m1"]
    assert db.last_judged(JUNK.reason) == []
    assert [record.id for record in db.unfinished()] == ["m2"]


def test_the_cursor_is_saved_only_with_the_messages(db):
    db.add_new(["m1"], "1")
    with pytest.raises(sqlite3.Error):
        db.add_new(["m2"], object())
    assert db.cursor() == "1"
    assert db.get("m2") is None


def test_a_decision_changes_only_a_waiting_message(db):
    db.add_new(["m1"], "1")
    db.set_state("m1", State.UNDONE)
    assert not db.leave("m1", JUNK)
    assert not db.start_move("m1", JUNK)
    assert not db.start_try("m1")
    assert db.get("m1").state is State.UNDONE


def test_addresses_can_be_removed_and_added_twice(db):
    for _ in range(2):
        db.add_address("blocked", "x@example.com")
    db.add_address("written_to", "y@example.com")
    db.remove_address("blocked", "X@example.com")
    assert db.lists().blocked == frozenset()
    assert db.lists().written_to == {"y@example.com"}


def test_a_bad_address_is_refused_without_quoting_it(db):
    with pytest.raises(ValueError) as caught:
        db.add_address("blocked", "SECRET")
    assert "SECRET" not in str(caught.value)
    with pytest.raises(sqlite3.IntegrityError):
        db.add_address("other", "x@example.com")


def test_watch_only_is_the_default(db):
    assert not db.moving_is_on()


@pytest.mark.parametrize(
    "value",
    [None, "", "1", 1, "on", "true", MOVING_ON.upper(), MOVING_ON + " ", b"\xff"],
)
def test_an_odd_setting_means_watch_only(db, value):
    db._db.execute("INSERT INTO settings VALUES (?, ?)", (MOVING, value))
    assert not db.moving_is_on()


def test_an_unreadable_setting_means_watch_only(db):
    db._db.execute("INSERT INTO settings VALUES (?, CAST(x'ff' AS TEXT))", (MOVING,))
    assert not db.moving_is_on()
    db._db.execute("DROP TABLE settings")
    assert not db.moving_is_on()


def test_only_the_exact_setting_switches_moving_on(db):
    db._db.execute("INSERT INTO settings VALUES (?, ?)", (MOVING, MOVING_ON))
    assert db.moving_is_on()
