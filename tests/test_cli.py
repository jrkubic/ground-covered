from groundcovered import cli, db
from groundcovered.config import load_settings


def test_setup_saves_credentials_without_browser(capsys):
    assert cli.main(["setup", "--client-id", "42", "--client-secret", "s3cret", "--no-browser"]) == 0
    s = load_settings()
    assert (s.client_id, s.client_secret) == ("42", "s3cret")
    out = capsys.readouterr().out
    assert "localhost" in out and "s3cret" not in out


def test_status_on_empty_home(capsys):
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "not connected" in out and "Activities:   0" in out


def test_sync_without_connection_explains(capsys):
    assert cli.main(["sync"]) == 1
    assert "groundcovered setup" in capsys.readouterr().out


def test_world_unknown_region(capsys):
    db.open_db(load_settings().db_path).close()
    assert cli.main(["world", "99"]) == 1
    assert "No region 99" in capsys.readouterr().out


def test_cli_survives_legacy_console_encoding(monkeypatch):
    import io
    import sys

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    assert cli.main(["status"]) == 0
    cli._print_progress("Listing activities\u2026 \u2192 done")
    sys.stdout.flush()
    # cp1252 has an ellipsis but no arrow, which must degrade to "?" instead of crashing.
    assert "Listing activities… ? done".encode("cp1252") in raw.getvalue()


def test_import_list_and_remove(tmp_path, capsys):
    from groundcovered import cli
    log = tmp_path / "log.csv"
    log.write_text("date,sport,duration\n2026-11-05 18:00,Yoga,1h\n2026-11-06 18:00,Yoga,45 min\n")
    assert cli.main(["import", str(log), "--no-place-names", "--tz", "UTC"]) == 0
    assert "Imported 2 activities." in capsys.readouterr().out
    assert cli.main(["imports"]) == 0
    line = capsys.readouterr().out.strip()
    assert line.endswith("2 activities  log.csv")
    assert cli.main(["imports", "--remove", line.split()[0]]) == 0
    assert "Removed 2 activities." in capsys.readouterr().out
    assert cli.main(["imports", "--remove", "nope"]) == 1
