import asyncio
import hashlib
import json

import httpx2
import pytest
from pydantic_ai import BinaryContent, ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel
from pypdf import PdfWriter

from xuntu.core.ai_provider import (
    AIProviderError,
    ModelConnection,
    build_pydantic_ai_model,
    check_ai_connection,
    list_ai_models,
    resolve_ai_api_key,
)
from xuntu.parsing.document import inspect_pdf, normalize, normalize_structure
from xuntu.parsing.local_vlm import (
    LocalVlmCancelled,
    LocalVlmError,
    LocalVlmParser,
    extract_json_object,
)
from xuntu.parsing.source_builder import render_pdf_page_png


def _make_pdf(path, pages=2):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=600, height=800)
    writer.write(path)
    return hashlib.sha256(path.read_bytes()).hexdigest(), inspect_pdf(path)


def test_render_pdf_page_png_produces_valid_png_and_caps_edge(tmp_path):
    pdf = tmp_path / "sample.pdf"
    _make_pdf(pdf, pages=1)
    png, w, h = render_pdf_page_png(pdf, 0, scale=3.0, max_edge_px=800)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert max(w, h) <= 800
    assert w > 0 and h > 0


def test_extract_json_object_handles_raw_and_fenced():
    assert extract_json_object('{"blocks": []}') == {"blocks": []}
    assert extract_json_object(
        'Here is the result:\n```json\n{"blocks": [], "tables": []}\n```'
    ) == {
        "blocks": [],
        "tables": [],
    }
    with pytest.raises(LocalVlmError):
        extract_json_object("not json at all")


def test_local_vlm_parser_via_pydantic_ai_emits_canonical_metrail_source_v1(tmp_path):
    pdf = tmp_path / "paper.pdf"
    sha, info = _make_pdf(pdf, pages=2)
    seen_images = []

    def fake_vlm(messages: list[ModelMessage], agent_info: AgentInfo) -> ModelResponse:
        # Verify BinaryContent PNG image was passed into Pydantic AI prompt.
        last = messages[-1]
        for part in last.parts:
            content = getattr(part, "content", None)
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, BinaryContent):
                        seen_images.append(item)
        if len(seen_images) == 1:
            payload = json.dumps(
                {
                    "blocks": [
                        {
                            "kind": "heading",
                            "text": "1 Introduction",
                            "bbox_1000": [100, 50, 500, 90],
                        },
                        {
                            "kind": "paragraph",
                            "text": "Out of range box dropped.",
                            "bbox_1000": [-10, 0, 1200, 50],
                        },
                    ],
                    "tables": [
                        {
                            "caption": "Table 1: Accuracy",
                            "rows": [["Model", "F1"], ["Ours", "92.4"]],
                            "bbox_1000": [100, 300, 900, 500],
                        }
                    ],
                    "figures": [
                        {"caption": "Figure 1: Pipeline", "bbox_1000": [100, 550, 900, 800]}
                    ],
                }
            )
            return ModelResponse(parts=[TextPart(payload)])
        return ModelResponse(
            parts=[
                TextPart(
                    '```json\n{"blocks":[{"kind":"paragraph","text":"Page two body."}],"tables":[],"figures":[]}\n```'
                )
            ]
        )

    parser = LocalVlmParser(
        {
            "vlm_provider": "google",
            "vlm_url": "",
            "vlm_model": "gemini-2.5-flash",
            "vlm_timeout": 60,
            "vlm_max_output_tokens": 2048,
            "vlm_render_scale": 1.5,
            "vlm_response_format": "json_object",
        },
        model_override=FunctionModel(fake_vlm),
    )

    progress_events = []
    chunks_bytes, structure_bytes = parser.parse_pdf(
        pdf, info, sha, source_name="paper.pdf", on_progress=progress_events.append
    )

    assert len(seen_images) == 2
    assert all(
        img.media_type == "image/png" and img.data.startswith(b"\x89PNG") for img in seen_images
    )
    assert progress_events[-1]["done"] == 2 and progress_events[-1]["total"] == 2
    assert progress_events[-1]["backend"] == "google:gemini-2.5-flash"

    blocks = normalize(chunks_bytes.decode("utf-8"), info)
    assert any(b["text"] == "1 Introduction" and b["location"] == "region" for b in blocks)
    assert any(b["text"] == "Out of range box dropped." and b["location"] == "page" for b in blocks)
    assert any(b["kind"] == "table" and "92.4" in b["text"] for b in blocks)
    assert any(b["page"] == 2 and "Page two body." in b["text"] for b in blocks)

    structure = json.loads(structure_bytes.decode("utf-8"))
    assert structure["schema"] == "metrail-source@1"
    assert structure["parser"] == "pydantic-ai:google"
    sources = normalize_structure(structure, info, sha)
    assert len(sources) >= 5
    assert any(s["kind"] == "table_cell" and s["text"] == "92.4" for s in sources)


def test_local_vlm_parser_honors_cancellation(tmp_path):
    pdf = tmp_path / "cancel.pdf"
    sha, info = _make_pdf(pdf, pages=2)
    parser = LocalVlmParser(
        {
            "vlm_provider": "openai_compatible",
            "vlm_url": "http://127.0.0.1:11434/v1",
            "vlm_model": "qwen2.5vl:7b",
        },
        model_override=FunctionModel(lambda m, i: ModelResponse(parts=[TextPart("{}")])),
    )
    with pytest.raises(LocalVlmCancelled):
        parser.parse_pdf(pdf, info, sha, is_cancelled=lambda: True)


def test_pydantic_ai_model_factory_constructs_openai_google_and_deepseek(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key")
    monkeypatch.delenv("XUNTU_VLM_API_KEY", raising=False)
    monkeypatch.delenv("XUNTU_VLM_API_KEY_FILE", raising=False)
    monkeypatch.delenv("XUNTU_VLM_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("XUNTU_VLM_BASE_URL", raising=False)

    async def check_all():
        m_oai, c1, meta1 = build_pydantic_ai_model(
            ModelConnection(
                provider="openai_compatible",
                model_name="qwen2.5vl:7b",
                base_url="http://127.0.0.1:11434/v1",
                use_proxy=False,
            )
        )
        assert isinstance(m_oai, OpenAIChatModel)
        assert meta1["provider"] == "openai_compatible"
        await c1.aclose()

        m_gem, c2, meta2 = build_pydantic_ai_model(
            ModelConnection(
                provider="google",
                model_name="gemini-2.5-flash",
                use_proxy=True,
            )
        )
        assert isinstance(m_gem, GoogleModel)
        assert meta2["endpoint_origin"] == "https://generativelanguage.googleapis.com:443"
        await c2.aclose()

        m_ds, c3, meta3 = build_pydantic_ai_model(
            ModelConnection(
                provider="deepseek",
                model_name="deepseek-chat",
                use_proxy=False,
            )
        )
        assert isinstance(m_ds, OpenAIChatModel)
        assert meta3["endpoint_origin"] == "https://api.deepseek.com:443"
        await c3.aclose()

    asyncio.run(check_all())


def test_check_ai_connection_normalizes_gemini_models_prefix(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    monkeypatch.delenv("XUNTU_VLM_API_KEY", raising=False)
    monkeypatch.delenv("XUNTU_VLM_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("XUNTU_VLM_BASE_URL", raising=False)

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            assert url == "https://generativelanguage.googleapis.com/v1beta/models"
            assert headers["x-goog-api-key"] == "gem-key"

            class Resp:
                status_code = 200

                def json(self):
                    return {"models": [{"name": "models/gemini-2.5-flash"}]}

            return Resp()

    monkeypatch.setattr(httpx2, "Client", FakeClient)
    result = check_ai_connection(
        ModelConnection(provider="google", model_name="gemini-2.5-flash", use_proxy=True)
    )
    assert result["compatible"] is True
    assert result["model_found"] is True


def test_list_ai_models_filters_gemini_generate_content_and_openai_compatible(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    monkeypatch.delenv("XUNTU_VLM_API_KEY", raising=False)
    monkeypatch.delenv("XUNTU_VLM_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("XUNTU_VLM_BASE_URL", raising=False)

    seen_urls: list[str] = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            seen_urls.append(url)

            class Resp:
                status_code = 200

                def __init__(self, data):
                    self._data = data

                def json(self):
                    return self._data

            if url.endswith("/v1beta/models"):
                return Resp(
                    {
                        "models": [
                            {
                                "name": "models/gemini-2.5-flash",
                                "displayName": "Gemini 2.5 Flash",
                                "supportedGenerationMethods": ["generateContent"],
                            },
                            {
                                "name": "models/text-embedding-004",
                                "displayName": "Text Embedding 004",
                                "supportedGenerationMethods": ["embedContent"],
                            },
                        ],
                        "nextPageToken": "page2",
                    }
                )
            if "pageToken=page2" in url:
                return Resp(
                    {
                        "models": [
                            {
                                "name": "models/gemini-2.5-pro",
                                "displayName": "Gemini 2.5 Pro",
                                "supportedGenerationMethods": ["generateContent"],
                            }
                        ]
                    }
                )
            return Resp(
                {
                    "data": [
                        {"id": "qwen2.5vl:7b"},
                        {"id": "deepseek-r1:14b"},
                    ]
                }
            )

    monkeypatch.setattr(httpx2, "Client", FakeClient)
    gemini_listed = list_ai_models(ModelConnection(provider="google", use_proxy=True))
    assert gemini_listed["count"] == 2
    assert [m["id"] for m in gemini_listed["models"]] == ["gemini-2.5-flash", "gemini-2.5-pro"]
    assert "text-embedding-004" in gemini_listed["all_ids"]
    assert len(seen_urls) == 2

    oai_listed = list_ai_models(
        ModelConnection(provider="openai_compatible", base_url="http://127.0.0.1:11434/v1")
    )
    assert oai_listed["count"] == 2
    assert [m["id"] for m in oai_listed["models"]] == ["qwen2.5vl:7b", "deepseek-r1:14b"]


def test_origin_bound_credentials_for_vlm(monkeypatch):
    monkeypatch.setenv("XUNTU_VLM_API_KEY", "vlm-secret")
    monkeypatch.setenv("XUNTU_VLM_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.delenv("XUNTU_VLM_ALLOWED_ORIGINS", raising=False)
    ollama = "http://127.0.0.1:11434/v1/chat/completions"
    assert resolve_ai_api_key("openai_compatible", ollama) == "vlm-secret"
    with pytest.raises(AIProviderError):
        resolve_ai_api_key("openai_compatible", "https://other.example.com/v1")


def test_run_agent_with_stream_retry_recovers_from_server_disconnect():
    from contextlib import asynccontextmanager

    from xuntu.core.ai_provider import run_agent_with_stream_retry

    calls: list[str] = []

    class FlakyAgent:
        @asynccontextmanager
        async def run_stream(self, prompt):
            calls.append("stream")
            if len(calls) == 1:
                raise httpx2.RemoteProtocolError("Server disconnected without sending a response.")

            class Streamed:
                async def get_output(self):
                    return "recovered-via-stream"

            yield Streamed()

        async def run(self, prompt):
            calls.append("run")

            class Result:
                output = "fallback"

            return Result()

    out = asyncio.run(run_agent_with_stream_retry(FlakyAgent(), "hello", max_attempts=3))
    assert out == "recovered-via-stream"
    assert calls == ["stream", "stream"]


def test_run_agent_with_stream_retry_recovers_from_503_and_reports_retry():
    from contextlib import asynccontextmanager

    from xuntu.core.ai_provider import run_agent_with_stream_retry

    class FakeModelHttpError(RuntimeError):
        def __init__(self, status_code: int, message: str):
            super().__init__(message)
            self.status_code = status_code

    calls = 0
    retry_events: list[tuple[int, int]] = []

    class OverloadedAgent:
        @asynccontextmanager
        async def run_stream(self, prompt):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise FakeModelHttpError(
                    503,
                    "status_code: 503, body: {'error': {'code': 503, 'message': 'This model is currently experiencing high demand.', 'status': 'UNAVAILABLE'}}",
                )
            if calls == 2:
                raise FakeModelHttpError(429, "status_code: 429, RESOURCE_EXHAUSTED")

            class Streamed:
                async def get_output(self):
                    return "ok-after-503-429"

            yield Streamed()

    out = asyncio.run(
        run_agent_with_stream_retry(
            OverloadedAgent(),
            "hello",
            max_attempts=4,
            base_delay=0.01,
            max_delay=0.05,
            on_retry=lambda nxt, lim, delay, err: retry_events.append((nxt, lim)),
        )
    )
    assert out == "ok-after-503-429"
    assert calls == 3
    assert retry_events == [(2, 4), (3, 4)]


def test_local_vlm_checkpoint_resumes_only_missing_pages(tmp_path):
    pdf = tmp_path / "resume.pdf"
    sha, info = _make_pdf(pdf, pages=3)
    ckpt = tmp_path / "ckpt"
    seen_pages: list[int] = []

    def fake_vlm(messages: list[ModelMessage], agent_info: AgentInfo) -> ModelResponse:
        text_prompt = ""
        for part in messages[-1].parts:
            content = getattr(part, "content", None)
            if isinstance(content, list):
                text_prompt = " ".join(x for x in content if isinstance(x, str))
        page_num = int(text_prompt.split("Parse PDF page ")[1].split(" of ")[0])
        seen_pages.append(page_num)
        return ModelResponse(
            parts=[
                TextPart(
                    json.dumps(
                        {
                            "blocks": [{"kind": "paragraph", "text": f"Page {page_num} text."}],
                            "tables": [],
                            "figures": [],
                        }
                    )
                )
            ]
        )

    parser = LocalVlmParser(
        {
            "vlm_provider": "google",
            "vlm_url": "",
            "vlm_model": "gemini-2.5-flash",
            "vlm_response_format": "json_object",
        },
        model_override=FunctionModel(fake_vlm),
    )

    # First parse only chunk [0, 1] into checkpoint.
    chunk1 = parser.parse_pdf_chunk(
        pdf,
        info,
        [0, 1],
        checkpoint_dir=ckpt,
        already_done=0,
        chunk_index=1,
        total_chunks=2,
    )
    assert chunk1.newly_parsed == [0, 1]
    assert seen_pages == [1, 2]

    # Full parse_pdf with the same checkpoint_dir must skip pages 1-2 and only parse page 3.
    chunks_bytes, _ = parser.parse_pdf(pdf, info, sha, checkpoint_dir=ckpt, chunk_size=2)
    assert seen_pages == [1, 2, 3]
    blocks = normalize(chunks_bytes.decode("utf-8"), info)
    assert [b["text"] for b in blocks] == ["Page 1 text.", "Page 2 text.", "Page 3 text."]


def test_extract_json_object_repairs_latex_backslashes_and_trailing_commas():
    raw = (
        '{"blocks": ['
        '{"kind": "equation", "text": "\\sum_{i=1}^n \\alpha_i = \\lambda", "bbox_1000": [10, 20, 900, 80]},'
        '], "tables": [], "figures": []}'
    )
    parsed = extract_json_object(raw)
    assert parsed["blocks"][0]["text"] == r"\sum_{i=1}^n \alpha_i = \lambda"


def test_run_agent_with_stream_retry_falls_back_on_stream_validation_error():
    from contextlib import asynccontextmanager

    from xuntu.core.ai_provider import run_agent_with_stream_retry

    calls: list[str] = []

    class StrictStreamAgent:
        @asynccontextmanager
        async def run_stream(self, prompt):
            calls.append("stream")
            raise RuntimeError(
                "Output validation failed during streaming, and retries are not supported in `run_stream()`"
            )
            yield  # pragma: no cover

        async def run(self, prompt):
            calls.append("run")

            class Result:
                output = "validated-via-run"

            return Result()

    out = asyncio.run(run_agent_with_stream_retry(StrictStreamAgent(), "hello", max_attempts=3))
    assert out == "validated-via-run"
    assert calls == ["stream", "run"]


def test_extract_json_object_salvages_truncated_dense_bibliography_json():
    truncated = (
        "```json\n"
        '{"blocks": ['
        '{"kind": "heading", "text": "References"},'
        '{"kind": "paragraph", "text": "[1] Alice et al. Paper One."},'
        '{"kind": "paragraph", "text": "[2] Bob et al. Paper Two that gets cut off mid-str'
    )
    # Without salvage, strict extraction fails so the caller knows to retry with larger max_tokens.
    with pytest.raises(LocalVlmError):
        extract_json_object(truncated, allow_truncated_salvage=False)
    # With salvage enabled on the final pass, all completed blocks are cleanly recovered.
    salvaged = extract_json_object(truncated, allow_truncated_salvage=True)
    assert [b["text"] for b in salvaged["blocks"]] == [
        "References",
        "[1] Alice et al. Paper One.",
    ]


def test_local_vlm_parser_retries_dense_page_with_expanded_max_tokens(tmp_path):
    pdf = tmp_path / "dense.pdf"
    sha, info = _make_pdf(pdf, pages=1)
    seen_max_tokens: list[int | None] = []

    def fake_vlm(messages: list[ModelMessage], agent_info: AgentInfo) -> ModelResponse:
        seen_max_tokens.append(
            agent_info.model_settings.get("max_tokens") if agent_info.model_settings else None
        )
        if len(seen_max_tokens) == 1:
            # First pass hits 4096 cap and truncates mid-JSON.
            return ModelResponse(
                parts=[
                    TextPart(
                        '{"blocks": [{"kind": "paragraph", "text": "[1] First ref."}, {"kind": "paragraph", "text": "[2] cut'
                    )
                ]
            )
        return ModelResponse(
            parts=[
                TextPart(
                    json.dumps(
                        {
                            "blocks": [
                                {"kind": "paragraph", "text": "[1] First ref. [2] Second ref."}
                            ],
                            "tables": [],
                            "figures": [],
                        }
                    )
                )
            ]
        )

    parser = LocalVlmParser(
        {
            "vlm_provider": "google",
            "vlm_url": "",
            "vlm_model": "gemini-3.5-flash-lite",
            "vlm_max_output_tokens": 4096,
            "vlm_response_format": "json_object",
        },
        model_override=FunctionModel(fake_vlm),
    )
    chunks_bytes, _ = parser.parse_pdf(pdf, info, sha)
    assert seen_max_tokens == [4096, 16384]
    blocks = normalize(chunks_bytes.decode("utf-8"), info)
    assert blocks[0]["text"] == "[1] First ref. [2] Second ref."


def test_build_pydantic_ai_model_disables_openai_sdk_retries(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek")
    monkeypatch.setenv("XUNTU_VLM_API_KEY", "sk-test-oai")
    monkeypatch.setenv(
        "XUNTU_VLM_ALLOWED_ORIGINS", "http://127.0.0.1:11434,https://api.deepseek.com"
    )

    async def _check():
        m_oai, c_oai, _ = build_pydantic_ai_model(
            ModelConnection(
                provider="openai_compatible",
                model_name="qwen2.5vl:7b",
                base_url="http://127.0.0.1:11434/v1",
            )
        )
        m_ds, c_ds, _ = build_pydantic_ai_model(
            ModelConnection(
                provider="deepseek",
                model_name="deepseek-chat",
                base_url="",
            )
        )
        try:
            assert m_oai.client.max_retries == 0
            assert m_ds.client.max_retries == 0
        finally:
            await c_oai.aclose()
            await c_ds.aclose()

    asyncio.run(_check())
