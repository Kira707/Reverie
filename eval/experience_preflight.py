"""Calibrate the small-window fixture using the real compaction implementation."""

from __future__ import annotations

import json

from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.events import make_tool_result_data, make_user_message_data
from backend.reverie_runtime.llm.types import LLMResult
from backend.reverie_runtime.session import MemoryEventStore
from backend.reverie_runtime.session.compaction import compact_session, request_size
from backend.reverie_runtime.session.projection import derive_messages
from backend.reverie_runtime.tools.registry import build_default_registry
from eval.experience_observe import MODEL, Observation, ObservedModel


class CalibrationModel(ObservedModel):
    async def complete(self, messages, max_tokens=2048, overrides=None):
        return LLMResult(content="""## User Objective & Latest Corrections
整理设备耗时，原定交付为 Markdown。

## Active Constraints & Authorizations
毫秒转秒，保留两位，忽略 sim。

## Verified Progress
已核对输入并分批读取记录。

## Decisions
以读取到的原始记录为后续汇总依据。

## Active Work / Blockers / Todos
继续核对剩余批次，再整理输出。

## Evidence & Reload Pointers
用已读取的批次文件路径按需回查原始行。

## Single Best Next Action
读取下一批设备耗时记录。""")


async def calibrate(fixture, prompt, batch_prompt):
    store = MemoryEventStore()
    registry = build_default_registry()
    model = CalibrationModel(Observation("RV-17", fixture/"hidden"), base_url="https://fixture.invalid",
                             api_key="", model_id=MODEL)
    ctx = RuntimeContext(session_id="preflight", project_id="preflight", workspace_root=fixture/"workspace",
                         store=store, model=model, tools=registry, system_prompt="Reverie",
                         metadata={"auto_compact":True})
    first = await store.append(ctx.session_id,"user/message",make_user_message_data(prompt))
    await store.append(ctx.session_id,"assistant/message",{"content":"输入已核对。"})
    hits = []
    for n in range(1,25):
        name = f"batch-{n}.txt"
        tool_id = f"calibration-{n}"
        await store.append_many(ctx.session_id,[
            ("user/message",make_user_message_data(batch_prompt.format(path=name))),
            ("assistant/message",{"content":"","tool_calls":[{
                "id":tool_id,"type":"function","function":{"name":"read","arguments":json.dumps({"path":name})},
            }]}),
            ("tool/call",{"tool_call_id":tool_id,"name":"read","arguments":json.dumps({"path":name})}),
            ("tool/result",make_tool_result_data(tool_call_id=tool_id,name="read",is_error=False,
                            content=(fixture/"workspace"/name).read_text(encoding="utf-8"))),
            ("assistant/message",{"content":f"Batch {n}, last receipt checked."}),
        ])
        result = await compact_session(ctx)
        if result.compacted:
            hits.append({"batch":n,"tier":result.tier,"covers":result.covers_to_seq})
        if result.compacted and result.tier=="l2" and result.covers_to_seq>=first.seq:
            messages = derive_messages(await store.read(ctx.session_id))
            if not any(prompt in str(m.get("content") or "") for m in messages):
                return {"passed":True,"batches":n,"events":hits,
                        "active_tokens":request_size(messages,registry.schemas())}
    return {"passed":False,"events":hits}

