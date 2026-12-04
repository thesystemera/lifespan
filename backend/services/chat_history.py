from sqlalchemy import select
from models.chat import ChatMessage

_CONTEXT_ROLES = ("user", "assistant", "boss")
_CURRENT_USER_BUDGET = 600
_CURRENT_ASSISTANT_BUDGET = 200
_PRIOR_TURN_BUDGETS = [
    (400, 300),
    (250, 200),
    (150, 120),
]
_PRIOR_TURN_BUDGET_TAIL = (100, 80)

def _budget_for_turn_back(turn_back_idx: int) -> tuple[int, int]:
    if turn_back_idx < len(_PRIOR_TURN_BUDGETS):
        return _PRIOR_TURN_BUDGETS[turn_back_idx]
    return _PRIOR_TURN_BUDGET_TAIL

async def build_context_text(
    conversation_id: str,
    db,
    limit: int,
    current_text_override: str | None = None,
) -> str:
    result = await db.execute(
        select(ChatMessage.content, ChatMessage.role)
        .where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role.in_(_CONTEXT_ROLES),
            ChatMessage.content != "",
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(max(limit * 4, 20))
    )
    rows = [
        (str(content or "").strip(), str(role or "").strip())
        for content, role in reversed(result.all())
        if str(content or "").strip()
    ]

    if not rows and current_text_override is None:
        return ""

    current_index = None
    for idx in range(len(rows) - 1, -1, -1):
        if rows[idx][1] in {"user", "boss"}:
            current_index = idx
            break

    if current_index is None and current_text_override is None:
        if not rows:
            return ""
        current_index = len(rows) - 1

    if current_index is not None:
        current_content, current_role = rows[current_index]
        prior = rows[:current_index]
    else:
        current_content, current_role = "", "user"
        prior = rows

    if current_text_override is not None:
        current_content = current_text_override
        current_role = "user"

    turn_pairs: list[tuple[tuple[str, str] | None, tuple[str, str] | None]] = []
    max_pairs = max(limit - 1, 0)
    i = len(prior) - 1
    while i >= 0 and len(turn_pairs) < max_pairs:
        _content, role = prior[i]
        if role == "assistant":
            if i - 1 >= 0 and prior[i - 1][1] in {"user", "boss"}:
                turn_pairs.append((prior[i - 1], prior[i]))
                i -= 2
            else:
                turn_pairs.append((None, prior[i]))
                i -= 1
        else:
            turn_pairs.append((prior[i], None))
            i -= 1

    blocks: list[str] = []
    total_pairs = len(turn_pairs)
    for chrono_idx, (user_msg, asst_msg) in enumerate(reversed(turn_pairs)):
        turn_back = total_pairs - 1 - chrono_idx
        user_budget, asst_budget = _budget_for_turn_back(turn_back)
        block_lines = [f"TURN {chrono_idx + 1}:"]
        if user_msg is not None:
            u_content, u_role = user_msg
            label = "boss" if u_role == "boss" else "user"
            block_lines.append(f"  {label}: {u_content[:user_budget]}")
        if asst_msg is not None:
            a_content, _a_role = asst_msg
            block_lines.append(f"  assistant: {a_content[:asst_budget]}")
        blocks.append("\n".join(block_lines))

    current_label = "boss" if current_role == "boss" else "user"
    current_block = [
        f"TURN {len(blocks) + 1} CURRENT:",
        f"  {current_label}: {current_content[:_CURRENT_USER_BUDGET]}",
    ]
    if current_index is not None and current_text_override is None:
        for content, role in rows[current_index + 1:]:
            if role == "assistant":
                current_block.append(f"  assistant: {content[:_CURRENT_ASSISTANT_BUDGET]}")
                break
    blocks.append("\n".join(current_block))

    return "\n\n".join(blocks)