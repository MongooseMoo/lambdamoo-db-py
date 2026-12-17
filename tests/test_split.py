import hashlib
from pathlib import Path

import pytest
from click.testing import CliRunner

from lambdamoo_db.cli import moodb_split
from lambdamoo_db.reader import load
from lambdamoo_db.split import MANIFEST, SplitError, first_difference, join_dir, read_manifest, split_bytes, verify_dir, write_split

PROJECT_ROOT = Path(__file__).parent.parent
V17_DBS = [
    PROJECT_ROOT / "tests" / "fixtures" / "TypedMapKeys.db",
    PROJECT_ROOT / "toastcore.db",
    PROJECT_ROOT / "toast2.db",
]


@pytest.mark.parametrize("name", ["Minimal.db", "Suspended.db"])
def test_older_formats_are_rejected(name):
    data = (PROJECT_ROOT / "tests" / "fixtures" / name).read_bytes()
    with pytest.raises(SplitError, match="format version 17"):
        split_bytes(data)


@pytest.mark.parametrize("path", V17_DBS, ids=lambda p: p.name)
def test_pieces_reassemble_exactly(path):
    data = path.read_bytes()
    pieces = split_bytes(data)
    assert b"".join(piece for _, piece in pieces) == data
    names = [name for name, _ in pieces]
    assert names[0] == "header.moo"
    assert "verbs.moo" in names


def test_one_piece_per_object_record():
    path = PROJECT_ROOT / "toastcore.db"
    db = load(str(path))
    names = [name for name, _ in split_bytes(path.read_bytes())]
    object_pieces = [n for n in names if n.startswith("objects/")]
    assert len(object_pieces) == db.total_objects
    verb_owners = {int(n.split("/")[1].removesuffix(".moo")) for n in names if n.startswith("verbs/")}
    assert verb_owners == {v.object for v in db.all_verbs() if v.code is not None}


def test_write_then_join_round_trips(tmp_path):
    data = (PROJECT_ROOT / "toastcore.db").read_bytes()
    stats = write_split(data, tmp_path)
    assert stats["written"] == stats["pieces"]
    assert join_dir(tmp_path) == data
    _, size, names = read_manifest(tmp_path)
    assert size == len(data) and len(names) == stats["pieces"]


def test_resplit_rewrites_only_changed_pieces(tmp_path):
    data = (PROJECT_ROOT / "toastcore.db").read_bytes()
    write_split(data, tmp_path)
    again = write_split(data, tmp_path)
    assert again["written"] == 0 and again["removed"] == 0

    pieces = dict(split_bytes(data))
    target = next(name for name in pieces if name.startswith("verbs/"))
    old_piece = pieces[target]
    ending = b"\r\n" if b"\r\n" in old_piece else b"\n"
    new_piece = old_piece.replace(ending + b"." + ending, ending + b'"edited";' + ending + b"." + ending, 1)
    assert new_piece != old_piece
    changed = data.replace(old_piece, new_piece, 1)
    stats = write_split(changed, tmp_path)
    assert stats["written"] == 1
    assert (tmp_path / target).read_bytes() == new_piece
    assert join_dir(tmp_path) == changed


def test_stale_pieces_are_removed_and_other_files_kept(tmp_path):
    data = (PROJECT_ROOT / "toastcore.db").read_bytes()
    write_split(data, tmp_path)
    (tmp_path / "objects" / "999999.moo").write_bytes(b"stale")
    (tmp_path / "README").write_text("keep me")
    stats = write_split(data, tmp_path)
    assert stats["removed"] == 1
    assert not (tmp_path / "objects" / "999999.moo").exists()
    assert (tmp_path / "README").read_text() == "keep me"


def test_tampered_piece_fails_join_and_is_located(tmp_path):
    data = (PROJECT_ROOT / "toastcore.db").read_bytes()
    write_split(data, tmp_path)
    piece = tmp_path / "objects" / "1.moo"
    content = bytearray(piece.read_bytes())
    content[5] ^= 0x01
    piece.write_bytes(bytes(content))
    with pytest.raises(SplitError, match="join mismatch"):
        join_dir(tmp_path)
    assert first_difference(tmp_path, data).endswith("(offset 5 in objects/1.moo)")


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_line_endings_are_preserved(tmp_path, ending):
    data = (PROJECT_ROOT / "tests" / "fixtures" / "TypedMapKeys.db").read_bytes()
    data = data.replace(b"\r\n", b"\n").replace(b"\n", ending)
    write_split(data, tmp_path)
    assert join_dir(tmp_path) == data
    assert b"\r" not in (tmp_path / MANIFEST).read_bytes()


# Recorded from the implementation before streaming (split.py at main, 2026-12-11):
# the CLI's summary line and a digest of every file it wrote, names and bytes.
PREVIOUS_SPLIT_OUTPUT = {
    "TypedMapKeys.db": ("split ok: 14 pieces, 14 written, 0 unchanged, 0 removed\n",
                        "fb3dd5325eee90633187614bfab1014b8c96315618686e50e579a0564a58a978"),
    "toastcore.db": ("split ok: 245 pieces, 245 written, 0 unchanged, 0 removed\n",
                     "0191688686f48653a6c7a045fe15538b403659c9c0a15fcf369cf11c88710ec3"),
    "toast2.db": ("split ok: 247 pieces, 247 written, 0 unchanged, 0 removed\n",
                  "c1b91a0dfcda16ffb4ef95d26f5d5f1cc17b7f1da93423ba7315ab90ec5a4ad4"),
}


def _tree_digest(root):
    digest = hashlib.sha256()
    # By name parts: Windows paths compare without case, so sorting the paths gave each system its own digest.
    for path in sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: p.relative_to(root).parts):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


@pytest.mark.parametrize("path", V17_DBS, ids=lambda p: p.name)
def test_split_output_matches_previous_implementation_and_rejoins_exactly(tmp_path, path):
    out = tmp_path / "split"
    result = CliRunner().invoke(moodb_split, [str(path), str(out)])
    assert result.exit_code == 0, result.output
    assert (result.output, _tree_digest(out)) == PREVIOUS_SPLIT_OUTPUT[path.name]
    assert join_dir(out) == path.read_bytes()
    verify_dir(out)


def test_verify_dir_rejects_tampered_piece(tmp_path):
    data = (PROJECT_ROOT / "toastcore.db").read_bytes()
    write_split(data, tmp_path)
    piece = tmp_path / "objects" / "1.moo"
    piece.write_bytes(piece.read_bytes() + b"x")
    with pytest.raises(SplitError, match="join mismatch"):
        verify_dir(tmp_path)


def test_oversized_piece_is_rejected(tmp_path):
    data = (PROJECT_ROOT / "toastcore.db").read_bytes()
    with pytest.raises(SplitError, match="exceed"):
        write_split(data, tmp_path, max_piece_bytes=1000)
    assert not (tmp_path / MANIFEST).exists()
