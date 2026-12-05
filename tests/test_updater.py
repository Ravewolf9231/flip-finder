import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from flipfinder import quickstart, settings, updater, winsetup


def release_json(version="0.2.40", with_sums=True, **extra):
    assets = [{"name": f"FlipFinder-Setup-{version}.exe", "size": 52_000_000,
               "browser_download_url": f"https://example.test/FlipFinder-Setup-{version}.exe"},
              {"name": f"FlipFinder-{version}-portable.zip", "browser_download_url": "https://example.test/p.zip"}]
    if with_sums:
        assets.append({"name": "SHA256SUMS.txt", "browser_download_url": "https://example.test/SHA256SUMS.txt"})
    return {"tag_name": f"v{version}", "body": "## What's new\n\n- Faster\n- Fixes", "draft": False,
            "prerelease": False, "published_at": "2026-12-05T10:00:00Z", "assets": assets,
            "html_url": "https://github.com/x/releases/tag/v" + version, **extra}


def test_version_compare():
    assert updater.parse_version("v0.2.40") == (0, 2, 40)
    assert updater.is_newer("0.2.40", "0.2.9")
    assert updater.is_newer("0.3", "0.2.99")
    assert not updater.is_newer("0.2.0", "0.2")
    assert not updater.is_newer("0.2.5", "0.2.5")


def test_latest_release_reads_github():
    r = updater.latest_release(lambda url: release_json())
    assert r.version == "0.2.40" and r.installer_name == "FlipFinder-Setup-0.2.40.exe" and r.size == 52_000_000
    assert r.checksums_url.endswith("SHA256SUMS.txt") and "Faster" in r.notes
    assert updater.latest_release(lambda url: None) is None                     # no releases yet
    assert updater.latest_release(lambda url: release_json(prerelease=True)) is None
    assert updater.latest_release(lambda url: {**release_json(), "assets": []}) is None


def test_when_to_offer(conn):
    r = updater.latest_release(lambda url: release_json())
    assert updater.should_offer(conn, r, manual=False, current="0.2.10")
    assert not updater.should_offer(conn, r, manual=False, current="0.2.40")
    updater.skip(conn, "0.2.40")
    assert not updater.should_offer(conn, r, manual=False, current="0.2.10")   # skipped: no nagging
    assert updater.should_offer(conn, r, manual=True, current="0.2.10")        # but you can still update later
    newer = updater.latest_release(lambda url: release_json("0.2.41"))
    assert updater.should_offer(conn, newer, manual=False, current="0.2.10")   # a newer one is offered again

    now = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
    assert updater.due_for_check(conn, now)
    updater.mark_checked(conn, now)
    assert not updater.due_for_check(conn, now + timedelta(hours=11))
    assert updater.due_for_check(conn, now + timedelta(hours=12))
    settings.put(conn, "update.auto_check", 0)
    assert not updater.due_for_check(conn, now + timedelta(days=3))


def fake_fetch(files: dict[str, bytes]):
    def fetch(url, dest: Path, progress):
        data = files[url]
        dest.write_bytes(data)
        progress(len(data), len(data))
    return fetch


def test_download_checks_the_checksum(tmp_path):
    r = updater.latest_release(lambda url: release_json())
    exe = b"MZ fake installer"
    good = f"{hashlib.sha256(exe).hexdigest()}  {r.installer_name}\n0000  other.zip\n".encode()
    seen = []
    path = updater.download(r, lambda d, t: seen.append((d, t)), folder=tmp_path,
                            fetch=fake_fetch({r.checksums_url: good, r.installer_url: exe}))
    assert path == tmp_path / r.installer_name and path.read_bytes() == exe and seen == [(len(exe), len(exe))]
    assert sorted(p.name for p in tmp_path.iterdir()) == [r.installer_name]   # no checksum or .part left

    bad = f"{'0' * 64}  {r.installer_name}\n".encode()
    with pytest.raises(updater.UpdateError, match="damaged"):
        updater.download(r, folder=tmp_path, fetch=fake_fetch({r.checksums_url: bad, r.installer_url: exe}))
    with pytest.raises(updater.UpdateError, match="doesn't list"):
        updater.download(r, folder=tmp_path, fetch=fake_fetch({r.checksums_url: b"", r.installer_url: exe}))
    nosums = updater.latest_release(lambda url: release_json(with_sums=False))
    with pytest.raises(updater.UpdateError, match="no checksum"):
        updater.download(nosums, folder=tmp_path, fetch=fake_fetch({}))
    assert not list(tmp_path.glob("*.part"))

    assert updater.cleanup_downloads(tmp_path) == 1 and not list(tmp_path.iterdir())


def test_install_runs_the_installer_quietly_and_remembers_an_unzipped_copy(conn, tmp_path, monkeypatch):
    copy = tmp_path / "Downloads" / "FlipFinder"
    (copy / "_internal").mkdir(parents=True)
    (copy / "FlipFinder.exe").write_bytes(b"")
    monkeypatch.setattr(updater, "program_dir", lambda: copy)
    calls = []
    updater.install(conn, tmp_path / "FlipFinder-Setup-0.2.40.exe", popen=lambda args, **kw: calls.append(args))
    assert calls[0][1:] == updater.INSTALL_ARGS and "/RELAUNCH=1" in calls[0]
    assert settings.get(conn, "update.old_copy") == str(copy)

    # the installed app (with its uninstaller) offers to remove the old copy
    installed = tmp_path / "Programs" / "FlipFinder"
    installed.mkdir(parents=True)
    (installed / "unins000.exe").write_bytes(b"")
    monkeypatch.setattr(updater, "program_dir", lambda: installed)
    assert updater.is_installed() and updater.old_copy_to_remove(conn) == copy
    (copy / "FlipFinder.exe").unlink()      # not an app folder any more: never offered for deletion
    assert updater.old_copy_to_remove(conn) is None

    calls.clear()
    updater.install(conn, installed / "x.exe", popen=lambda args, **kw: calls.append(args))
    assert calls   # installed copies update in place


def test_windows_helpers_are_safe_elsewhere(monkeypatch, tmp_path):
    assert not winsetup.available()                     # tests don't run as a frozen Windows app
    assert winsetup.starts_with_windows() is False
    assert winsetup.set_background_search(True) == "Only available in the installed Windows app."
    cmd = winsetup.schedule_command(3, tmp_path / "flipfinder-cli.exe")
    assert cmd[:4] == ["schtasks", "/Create", "/F", "/TN"] and cmd[-2:] == ["/TR", f'"{tmp_path / "flipfinder-cli.exe"}" run']
    assert winsetup.schedule_command(99)[cmd.index("/MO") + 1] == "23"


def test_quickstart_searches_and_profile(conn):
    assert quickstart.parse_custom("vintage starter jacket, Filson tin cloth\nfilson TIN cloth;  ab") == \
        ["vintage starter jacket", "Filson tin cloth"]
    picks = [s for s in quickstart.STARTERS if s.query in quickstart.DEFAULT_PICKS]
    assert quickstart.add_searches(conn, picks, ["filson tin cloth"], min_profit_cents=1500, min_score=60,
                                   custom_max_cents=4000) == 6
    assert quickstart.add_searches(conn, picks, ["FILSON tin cloth"], min_profit_cents=1500, min_score=60) == 0
    row = conn.execute("SELECT max_price_cents, min_profit_cents, min_flip_score FROM saved_searches "
                       "WHERE query = 'filson tin cloth'").fetchone()
    assert tuple(row) == (4000, 1500, 60)

    assert quickstart.needs_setup(conn)
    p = quickstart.load_profile(conn)
    p.platform, p.zip_code, p.buyer_pays_shipping, p.purchase_tax_pct, p.weekly_goal = "poshmark", "43215", False, 7.25, 15
    quickstart.save_profile(conn, p)
    again = quickstart.load_profile(conn)
    assert (again.platform, again.zip_code, again.buyer_pays_shipping, again.purchase_tax_pct, again.weekly_goal) == \
        ("poshmark", "43215", False, 7.25, 15)
    p.zip_code = "4321"
    with pytest.raises(ValueError, match="ZIP"):
        quickstart.save_profile(conn, p)
    quickstart.mark_done(conn)
    assert not quickstart.needs_setup(conn)
