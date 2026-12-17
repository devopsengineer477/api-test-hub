"""Save-copy fidelity: edited copies keep the original layout and formats."""
import copy
import textwrap
import zipfile
from pathlib import Path

from ath.bruno.bru_writer import request_to_bru
from ath.bruno.parser import _normalize_request, load_collection, parse_bru_file, parse_bru_text
from ath.bruno.save_copy import save_collection_copy


ROOT_EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "bruno-hub-api"


def _write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text), encoding="utf-8")


def _fixture(root):
    _write(root / "bruno.json", '{\n  "version": "1",\n  "name": "Orig",\n  "type": "collection"\n}\n')
    _write(root / "docs" / "readme.md", "# hello\n")
    _write(root / "environments" / "local.bru", """\
        vars {
          baseUrl: http://127.0.0.1:9
          token: real-secret
        }
        vars:secret [
          token
        ]
        """)
    _write(root / "api" / "folder.bru", """\
        meta {
          name: api
        }

        headers {
          X-Folder: yes
        }
        """)
    _write(root / "api" / "get.bru", """\
        meta {
          name: Get
          type: http
          seq: 1
        }

        get {
          url: {{baseUrl}}/get
          body: none
          auth: none
        }

        assert {
          res.status: eq 200
        }
        """)
    _write(root / "api" / "create.bru", """\
        meta {
          name: Create
          type: http
          seq: 2
        }

        post {
          url: {{baseUrl}}/create
          body: json
          auth: bearer
        }

        headers {
          X-Req: 1
        }

        auth:bearer {
          token: {{token}}
        }

        body:json {
          {
            "name": "hello"
          }
        }

        script:post-response {
          bru.setVar("id", res.body.id);
        }

        assert {
          res.status: eq 200
        }
        """)
    _write(root / "api" / "list.yml", """\
        info:
          name: List
          type: http
          seq: 3
        http:
          method: GET
          url: "{{baseUrl}}/list"
          headers:
            - name: Accept
              value: application/json
        """)
    return root


def _snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _draft_from(coll):
    """Mimic the UI payload: normalized requests + env dicts with masked secrets."""
    reqs = copy.deepcopy(coll["requests"])
    envs = copy.deepcopy(coll["environments"])
    for e in envs:
        for s in e.get("secrets") or []:
            if s in e["variables"]:
                e["variables"][s] = "***"
    return {"requests": reqs, "environments": envs}


def _by_rel(coll):
    return {r["rel_path"]: r for r in coll["requests"]}


def test_bru_writer_round_trips_example_requests():
    keys = ["name", "seq", "method", "url", "body_mode", "body_type", "auth_mode", "headers", "params",
            "body", "body_form", "auth", "vars", "vars_post_response", "assertions", "scripts", "tests", "docs"]
    files = sorted(ROOT_EXAMPLES.glob("*.bru"))
    assert files, "examples missing"
    for f in files:
        original = _normalize_request(parse_bru_file(f), ROOT_EXAMPLES)
        back = _normalize_request(parse_bru_text(request_to_bru(original)), ROOT_EXAMPLES)
        diffs = [k for k in keys if (original.get(k) or None) != (back.get(k) or None)]
        assert diffs == [], f"{f.name}: {diffs}"


def test_bru_writer_round_trips_scripts_tests_docs_and_graphql(tmp_path):
    req = {
        "name": "Complex", "seq": 4, "method": "POST", "url": "{{baseUrl}}/g",
        "body_mode": "graphql", "body_type": "graphql",
        "body": "query {\n  me { id }\n}",
        "body_graphql_vars": "{\"x\": 1}",
        "auth_mode": "none", "headers": {"A": "1"}, "params": {"q": "2"},
        "auth": {}, "vars": {"pre": "v"}, "vars_post_response": {"post": "res.body.id"},
        "assertions": [{"expression": "res.status", "operator": "eq 200"}],
        "scripts": {"pre_request": "bru.setVar(\"a\", 1);", "post_response": "bru.setVar(\"b\", 2);"},
        "tests": "test(\"ok\", function() { expect(1).to.equal(1); });",
        "docs": "Some docs\nsecond line",
    }
    p = tmp_path / "complex.bru"
    p.write_text(request_to_bru(req), encoding="utf-8")
    back = _normalize_request(parse_bru_file(p), tmp_path)
    for k in ["method", "url", "body", "body_graphql_vars", "headers", "params", "vars",
              "vars_post_response", "assertions", "scripts", "tests", "docs"]:
        assert back.get(k) == req.get(k) or (not req.get(k) and not back.get(k)), k


def test_fidelity_copy_keeps_untouched_files_and_rewrites_only_edits(tmp_path):
    src = _fixture(tmp_path / "orig")
    before = _snapshot(src)
    coll = load_collection(src)
    draft = _draft_from(coll)

    by = {r["rel_path"]: r for r in draft["requests"]}
    by["api/create.bru"]["url"] = "{{baseUrl}}/v2/create"
    by["api/create.bru"]["headers"] = {**by["api/create.bru"]["headers"], "X-New": "1"}
    by["api/list.yml"]["url"] = "{{baseUrl}}/v2/list"
    draft["environments"][0]["variables"]["baseUrl"] = "http://127.0.0.1:19"

    dest = tmp_path / "collections" / "Copy"
    summary = save_collection_copy(src, draft, dest, "Renamed Copy")

    # untouched content is byte-identical
    assert (dest / "api" / "folder.bru").read_bytes() == before["api/folder.bru"]
    assert (dest / "api" / "get.bru").read_bytes() == before["api/get.bru"]
    assert (dest / "docs" / "readme.md").read_bytes() == before["docs/readme.md"]
    # edited files keep their original format
    assert (dest / "api" / "create.bru").is_file()
    assert not (dest / "api" / "create.yml").exists()
    assert (dest / "api" / "list.yml").is_file()
    # collection renamed
    assert '"name": "Renamed Copy"' in (dest / "bruno.json").read_text()
    # source never modified
    assert _snapshot(src) == before

    rewritten = {r["rel_path"] for r in summary["rewritten_requests"]}
    assert rewritten == {"api/create.bru", "api/list.yml"}
    assert summary["unchanged_requests"] == 1  # get.bru
    assert "local" in summary["rewritten_environments"]


def test_fidelity_copy_reloads_with_edits_and_inherited_defaults(tmp_path):
    src = _fixture(tmp_path / "orig")
    coll = load_collection(src)
    draft = _draft_from(coll)
    by = {r["rel_path"]: r for r in draft["requests"]}
    by["api/create.bru"]["url"] = "{{baseUrl}}/v2/create"
    by["api/create.bru"]["headers"] = {**by["api/create.bru"]["headers"], "X-New": "1"}
    by["api/list.yml"]["url"] = "{{baseUrl}}/v2/list"

    dest = tmp_path / "copy"
    save_collection_copy(src, draft, dest, "Copy")
    re_coll = load_collection(dest)
    assert re_coll["name"] == "Copy"
    got = _by_rel(re_coll)
    assert got["api/create.bru"]["url"] == "{{baseUrl}}/v2/create"
    assert got["api/create.bru"]["headers"]["X-New"] == "1"
    # folder default still applies after reload, and is not duplicated into the request file
    assert got["api/create.bru"]["headers"]["X-Folder"] == "yes"
    assert "X-Folder" not in (dest / "api" / "create.bru").read_text()
    assert got["api/list.yml"]["url"] == "{{baseUrl}}/v2/list"
    assert got["api/list.yml"]["headers"]["Accept"] == "application/json"
    # the script and body of the edited .bru request survived
    assert "bru.setVar" in got["api/create.bru"]["scripts"]["post_response"]
    assert '"name": "hello"' in got["api/create.bru"]["body"]


def test_masked_secret_keeps_original_value(tmp_path):
    src = _fixture(tmp_path / "orig")
    coll = load_collection(src)
    draft = _draft_from(coll)  # token is masked as '***'
    draft["environments"][0]["variables"]["baseUrl"] = "http://127.0.0.1:19"

    dest = tmp_path / "copy"
    save_collection_copy(src, draft, dest, "Copy")
    env_text = (dest / "environments" / "local.bru").read_text()
    assert "real-secret" in env_text
    assert "***" not in env_text
    reloaded = load_collection(dest)
    env = reloaded["environments"][0]
    assert env["variables"]["token"] == "real-secret"
    assert "token" in env["secrets"]
    assert env["variables"]["baseUrl"] == "http://127.0.0.1:19"


def test_removed_request_is_deleted_from_copy(tmp_path):
    src = _fixture(tmp_path / "orig")
    coll = load_collection(src)
    draft = _draft_from(coll)
    draft["requests"] = [r for r in draft["requests"] if r["rel_path"] != "api/list.yml"]

    dest = tmp_path / "copy"
    summary = save_collection_copy(src, draft, dest, "Copy")
    assert not (dest / "api" / "list.yml").exists()
    assert (src / "api" / "list.yml").is_file()  # source untouched
    assert summary["removed_requests"] == ["api/list.yml"]


def test_removing_inherited_header_warns_instead_of_silently_keeping(tmp_path):
    src = _fixture(tmp_path / "orig")
    coll = load_collection(src)
    draft = _draft_from(coll)
    by = {r["rel_path"]: r for r in draft["requests"]}
    by["api/create.bru"]["headers"] = {"X-Req": "1"}  # X-Folder is inherited; cannot be removed here
    by["api/create.bru"]["url"] = "{{baseUrl}}/v3/create"

    dest = tmp_path / "copy"
    summary = save_collection_copy(src, draft, dest, "Copy")
    assert any("X-Folder" in w for w in summary["warnings"])
    assert "url: {{baseUrl}}/v3/create" in (dest / "api" / "create.bru").read_text()


def test_zip_source_fidelity_copy(tmp_path):
    src = _fixture(tmp_path / "orig")
    zip_path = tmp_path / "orig.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        for p in src.rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(tmp_path))
    coll = load_collection(zip_path)
    draft = _draft_from(coll)
    draft["requests"][0]["url"] = "{{baseUrl}}/zip-edit"

    dest = tmp_path / "copy"
    save_collection_copy(zip_path, draft, dest, "From Zip")
    assert (dest / "environments" / "local.bru").is_file()
    got = _by_rel(load_collection(dest))
    edited = [r for r in got.values() if r["url"] == "{{baseUrl}}/zip-edit"]
    assert len(edited) == 1


def test_draft_without_scripts_or_tests_keeps_them(tmp_path):
    """A UI payload that omits scripts/tests must not erase them from the copy."""
    src = _fixture(tmp_path / "orig")
    _write(src / "api" / "create.bru", (src / "api" / "create.bru").read_text() + """
tests {
  test("ok", function() { expect(res.status).to.equal(200); });
}
""")
    coll = load_collection(src)
    draft = _draft_from(coll)
    for r in draft["requests"]:
        r.pop("scripts", None)
        r.pop("tests", None)
    by = {r["rel_path"]: r for r in draft["requests"]}
    by["api/get.bru"]["url"] = "{{baseUrl}}/get-edited"  # a real edit elsewhere

    dest = tmp_path / "copy"
    summary = save_collection_copy(src, draft, dest, "Copy")
    reloaded = _by_rel(load_collection(dest))
    assert "bru.setVar" in reloaded["api/create.bru"]["scripts"]["post_response"]
    assert "expect(res.status)" in reloaded["api/create.bru"]["tests"]
    assert reloaded["api/get.bru"]["url"] == "{{baseUrl}}/get-edited"
    rewritten = {r["rel_path"] for r in summary["rewritten_requests"]}
    assert rewritten == {"api/get.bru"}  # nothing else was touched


def test_unedited_draft_rewrites_nothing(tmp_path):
    src = _fixture(tmp_path / "orig")
    before = _snapshot(src)
    coll = load_collection(src)
    draft = _draft_from(coll)
    # simulate UI-side empties: '' for absent text fields, {} for absent scripts
    for r in draft["requests"]:
        r["tests"] = r.get("tests") or ""
        r["scripts"] = {"pre_request": "", "post_response": ""} if not r.get("scripts") else r["scripts"]
    dest = tmp_path / "copy"
    summary = save_collection_copy(src, draft, dest, "Copy")
    assert summary["rewritten_requests"] == []
    assert summary["unchanged_requests"] == len(coll["requests"])
    for rel, data in before.items():
        if rel == "bruno.json":
            continue
        assert (dest / rel).read_bytes() == data, rel


def test_ui_payload_keeps_scripts_and_tests():
    from ath.ui.server import _redact_collection_for_ui
    coll = load_collection(ROOT_EXAMPLES)
    coll["requests"][0] = dict(coll["requests"][0], scripts={"pre_request": "x"}, tests="t")
    out = _redact_collection_for_ui(coll)
    assert out["requests"][0]["scripts"] == {"pre_request": "x"}
    assert out["requests"][0]["tests"] == "t"
