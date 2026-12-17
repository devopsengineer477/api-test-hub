"""Bruno path parameters (`params:path` / `/users/:id`): parse, save, and substitute."""
import json

from ath.bruno.bru_writer import request_to_bru
from ath.bruno.parser import load_collection, parse_bru_text
from ath.bruno.runner import BrunoRunner, _substitute_path_params
from ath.bruno.writer import request_to_yaml

BRU = """meta {
  name: Get User
  type: http
  seq: 1
}

get {
  url: {{baseUrl}}/users/:id/posts/:postId?verbose=1
  body: none
  auth: none
}

params:path {
  id: 42
  postId: 7
}
"""


def test_bru_params_path_is_parsed_separately_from_query():
    req = parse_bru_text(BRU)
    assert req["path_params"] == {"id": "42", "postId": "7"}
    assert req.get("params") in ({}, None)


def test_substitute_fills_only_path_segments_and_encodes_values():
    url = "http://127.0.0.1:8000/users/:id/posts/:pid?x=:id"
    assert _substitute_path_params(url, {"id": "a b", "pid": "7"}) == "http://127.0.0.1:8000/users/a%20b/posts/7?x=:id"
    assert _substitute_path_params("http://h:8080/x/:missing", {"id": "1"}) == "http://h:8080/x/:missing"
    assert _substitute_path_params("http://h:8080/x", {}) == "http://h:8080/x"


def test_bru_round_trip_keeps_params_path_block():
    req = parse_bru_text(BRU)
    text = request_to_bru(req)
    assert "params:path {" in text
    again = parse_bru_text(text)
    assert again["path_params"] == req["path_params"]
    assert again["url"] == req["url"]


def test_yaml_path_params_are_parsed_and_written_with_type_path(tmp_path):
    yaml_req = (
        "info:\n  name: Get User\n  type: http\n  seq: 1\n"
        "http:\n  method: GET\n  url: \"{{baseUrl}}/users/:id\"\n"
        "  params:\n    - name: id\n      value: '42'\n      type: path\n"
        "    - name: verbose\n      value: '1'\n      type: query\n"
    )
    col = tmp_path / "col"
    (col / "api").mkdir(parents=True)
    (col / "bruno.json").write_text(json.dumps({"version": "1", "name": "C", "type": "collection"}), encoding="utf-8")
    (col / "api" / "get.yml").write_text(yaml_req, encoding="utf-8")
    coll = load_collection(col)
    req = coll["requests"][0]
    assert req["path_params"] == {"id": "42"}
    assert req["params"] == {"verbose": "1"}
    out = request_to_yaml(req)
    assert "type: path" in out and "type: query" in out


def test_runner_sends_the_filled_url(tmp_path):
    col = tmp_path / "col"
    (col / "api").mkdir(parents=True)
    (col / "bruno.json").write_text(json.dumps({"version": "1", "name": "C", "type": "collection"}), encoding="utf-8")
    (col / "api" / "get-user.bru").write_text(BRU, encoding="utf-8")
    report = BrunoRunner().run_collection(col, environment=None, dry_run=True)
    sent = report["results"][0]["request"]["url"]
    assert sent.endswith("/users/42/posts/7?verbose=1"), sent
    assert ":id" not in sent


def test_save_copy_keeps_and_writes_path_param_edits(tmp_path):
    import copy
    from ath.bruno.save_copy import save_collection_copy

    col = tmp_path / "col"
    (col / "api").mkdir(parents=True)
    (col / "bruno.json").write_text(json.dumps({"version": "1", "name": "C", "type": "collection"}), encoding="utf-8")
    (col / "api" / "get-user.bru").write_text(BRU, encoding="utf-8")
    coll = load_collection(col)
    reqs = copy.deepcopy(coll["requests"])
    reqs[0]["path_params"]["id"] = "99"
    draft = {"requests": reqs, "environments": copy.deepcopy(coll["environments"]), "name": "C"}
    summary = save_collection_copy(col, draft, tmp_path / "dest", "C copy")
    assert summary["rewritten_requests"][0]["changed"] == ["path_params"]
    saved = (tmp_path / "dest" / "api" / "get-user.bru").read_text(encoding="utf-8")
    assert "params:path {" in saved and "id: 99" in saved and "postId: 7" in saved
