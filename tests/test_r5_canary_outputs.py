"""Canary output boundaries using only synthetic fixtures."""

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from backend.reverie_runtime.llm.types import LLMDelta, LLMResult
from backend.reverie_runtime.sandbox.workspace import PathContainmentError
from eval import build_subset, canary_guard
from eval.runner import redact_summary_for_git, run_eval_ablation


def _directory_link(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt" or subprocess.run(
            ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)], capture_output=True,
        ).returncode:
            pytest.skip("Filesystem directory links are unavailable")


def _manifest_only(dataset):
    dataset.mkdir(parents=True)
    (dataset / "manifest.json").write_text('{"canary_protected": true}', encoding="utf-8")


@pytest.mark.parametrize("target", ["traversal", "repo", "docs", "link", "private-root"])
async def test_canary_rejects_escaped_outputs_before_decrypt_or_writes(tmp_path, monkeypatch, target):
    repo = tmp_path / "repo"
    private = repo / "private"
    private.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    dataset = private / "source"
    _manifest_only(dataset)
    monkeypatch.chdir(repo)

    def never_called(*_args, **_kwargs):
        pytest.fail("Dataset download or decryption ran before containment validation")

    monkeypatch.setitem(sys.modules, "datasets", SimpleNamespace(load_dataset=never_called))
    monkeypatch.setattr(build_subset, "decrypt_record", never_called)
    if target == "link":
        _directory_link(private / "escape", outside)
    output = {
        "traversal": private.relative_to(repo) / ".." / ".." / "outside" / "new",
        "repo": repo,
        "docs": repo / "docs" / "public",
        "link": private / "escape" / "new",
        "private-root": private,
    }[target]
    before = list(repo.iterdir()), list(private.iterdir()), list(dataset.iterdir())
    public = repo / "reports" / "summary.json"
    with pytest.raises(ValueError, match="Canary plaintext output"):
        build_subset.build_browsecomp_subset(output_dir=output, private_root=private)
    with pytest.raises(ValueError, match="Canary plaintext output"):
        await run_eval_ablation(
            dataset_dir=dataset, run_dir=output, run_id="canary-test", model=object(),
            private_root=private, redacted_summary_out=public,
        )
    assert (list(repo.iterdir()), list(private.iterdir()), list(dataset.iterdir())) == before
    assert list(outside.iterdir()) == []


def test_default_canary_root_cannot_be_relocated(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    private = tmp_path / "private"
    _directory_link(private, outside)
    monkeypatch.setattr(canary_guard, "_PRIVATE_ROOT", private)
    with pytest.raises(ValueError, match="private root must resolve"):
        build_subset.build_browsecomp_subset(output_dir=private / "corpus")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("artifact", ["corpus", "trajectories", "public"])
async def test_canary_validates_nested_artifact_destinations_before_writes(tmp_path, artifact):
    private = tmp_path / "private"
    dataset = private / "corpus"
    _manifest_only(dataset)
    run = private / "run"
    outside = tmp_path / "outside"
    outside.mkdir()

    if artifact == "corpus":
        _directory_link(dataset / "workspace", outside)
        with pytest.raises(PathContainmentError):
            build_subset.build_browsecomp_subset(output_dir=dataset, private_root=private)
    else:
        run.mkdir()
        if artifact == "trajectories":
            _directory_link(run / "trajectories", outside)
            error = "escapes workspace"
            public = None
        else:
            _directory_link(outside / "report-alias", run)
            error = "separate from the raw run"
            public = outside / "report-alias" / "summary.json"
        before = list(outside.iterdir()), list(run.iterdir())
        with pytest.raises(ValueError, match=error):
            await run_eval_ablation(
                dataset_dir=dataset, run_dir=run, run_id="canary-test", model=object(),
                private_root=private, redacted_summary_out=public,
            )
        assert (list(outside.iterdir()), list(run.iterdir())) == before
    assert not list(outside.glob("*.json"))
    assert not (dataset / "tasks.jsonl").exists()


async def test_canary_private_build_run_and_public_projection(tmp_path, monkeypatch):
    private = tmp_path / "private"
    dataset, run = private / "corpus", private / "run"
    public = tmp_path / "release" / "summary.json"
    question = "Synthetic Canary question"
    answer = "Synthetic Canary answer"
    document = "Synthetic Canary document"
    encrypt = build_subset.encrypt_canary_string
    monkeypatch.setitem(sys.modules, "datasets", SimpleNamespace(load_dataset=lambda *_args, **_kwargs: [{
        "query_id": "private-task-id", "query": encrypt(question), "answer": encrypt(answer),
        "gold_docs": [{"docid": "private-doc-id", "text": encrypt(document)}],
    }]))
    build_subset.build_browsecomp_subset(output_dir=dataset, target_corpus_size=1, private_root=private)
    assert document in (dataset / "workspace" / ".parsed" / "doc_private-doc-id.md").read_text(encoding="utf-8")

    class Model:
        model_id = "deepseek-v4.1-flash"
        context_window = 20_000

        async def stream(self, *_args, **_kwargs):
            yield LLMDelta(result=LLMResult(content=answer, finish_reason=str(dataset)))

    summary = await run_eval_ablation(
        dataset_dir=dataset, run_dir=run, run_id="private-run", model=Model(),
        redacted_summary_out=public, private_root=private, n_bootstrap=5,
    )
    checkpoint = (run / "trajectories" / "bc_private-task-id.json").read_text(encoding="utf-8")
    assert question in checkpoint and answer in checkpoint
    assert question in (run / "summary.json").read_text(encoding="utf-8")
    published = public.read_text(encoding="utf-8")
    assert all(value not in published for value in (
        question, answer, document, "private-task-id", "private-doc-id", "private-run",
        json.dumps(str(dataset), ensure_ascii=False)[1:-1],
    ))
    report = json.loads(published)
    assert report["redacted"] is True and report["canary_protected"] is True
    assert report["run_id"] == "release"
    assert report["tasks"][0]["task_id"] == "task_001"
    assert report["arms"]["g1"]["accuracy"] == 1.0
    with pytest.raises(ValueError, match="Invalid Canary document count"):
        redact_summary_for_git({**summary, "num_docs": question})
