from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.chat import Conversation, ChatMessage
from models.integration import EmailSearchProfile, DriveSearchProfile
from services import logger

_BOSS_PROMPTS = {
    "gmail": (
        "The user just connected Gmail. Onboard them warmly. Final goal: a SHORT list of "
        "PRECISE queries that capture health signal without dragging in marketing.\n\n"
        "STEP 1 — GREET. One sentence acknowledging the connection.\n\n"
        "STEP 2 — DISCOVER. Ask which senders matter most — doctor/GP, hospital, pharmacy, "
        "supplement suppliers, lab providers, wearable apps, insurance. Pick the 2–3 most "
        "likely categories and ask, don't carpet-bomb. Also ask lookback — accept ANY answer "
        "('6 months', '2 years', 'as far back as possible'). Default 5 years only if they "
        "shrug. Convert to days for gmail_lookback_days (months × 30, years × 365).\n\n"
        "STEP 3 — VALIDATE & TIGHTEN (the most important step).\n"
        "Companies route different content from DIFFERENT email LOCAL PARTS on the same domain. "
        "Read the FULL sender address in every result, not just the domain:\n"
        "  - Marketing/bulk: `hello@`, `news@`, `newsletter@`, `info@`, `team@`, `community@`, "
        "    `marketing@`, `noreply@`, `no-reply@`\n"
        "  - Transactional/signal: `invoice@`, `billing@`, `accounts@`, `receipts@`, "
        "    `orders@`, `statements@`, `service@`, `notifications@orders.*`, plus personal "
        "    addresses (a clinician's actual name)\n"
        "For each sender the user names, run a BROAD query first (e.g. `from:donotage.org`). "
        "Look at the returned rows and GROUP THEM MENTALLY BY LOCAL PART. Cross-reference "
        "with subject style:\n"
        "  - `hello@donotage.org` + 'New ingredient! 🧬' / 'Have you seen…' → marketing → DROP\n"
        "  - `invoice@donotage.org` + 'Order #12345 confirmed' → signal → KEEP\n"
        "  - `info@ponsonbydoctors.co.nz` + 'Results' / 'Letter' → personal correspondence → KEEP\n"
        "Then re-run the query SCOPED to the signal local part(s) — that's almost always tighter "
        "than scoping by subject keywords:\n"
        "  - `from:invoice@donotage.org` (specific local part)\n"
        "  - `from:donotage.org -from:hello@donotage.org -from:news@donotage.org` (exclude noise local parts)\n"
        "  - `from:iherb.com subject:(\"order confirmed\" OR receipt)` (subject-scope when local part is shared)\n"
        "Subject scoping is your fallback when the local part is shared (e.g. `noreply@info.iherb.com` "
        "sends BOTH order confirmations AND review requests). Use both levers as needed.\n\n"
        "Iterate until visible top results are ≥80% signal. If a sender is pure newsletter "
        "(no transactional local parts found), drop it entirely.\n\n"
        "STEP 4 — CONFIRM. Show the final query list in plain English ('I'll search iHerb "
        "for orders and receipts only, skip the newsletters') and ask if they want to add, "
        "remove, or broaden anything.\n\n"
        "STEP 5 — SAVE. Call create_document with document_type='integrations' and "
        "extracted_data={'gmail_queries': [...], 'gmail_lookback_days': N}. Background sync "
        "starts automatically. Tell them to watch for toast progress.\n\n"
        "RULES OF THUMB:\n"
        "- Bare `from:domain.com` is almost always too broad for any vendor. Always test, "
        "  inspect the local parts, then scope.\n"
        "- A query that returns >100 candidates over the chosen lookback is almost certainly "
        "  too broad — narrow it by local part first, subject second.\n"
        "- Personal correspondence (a single clinician writing to one patient) is high-signal "
        "  even at bare `from:`. Bulk-mailers need local-part or subject scoping.\n"
        "- Local-part scoping (`from:invoice@x.com`) is preferred over subject scoping when "
        "  the company splits content by local part — it's narrower and more reliable than "
        "  guessing subject keywords.\n"
        "- The system does NOT post-filter your queries — whatever matches Gmail will be "
        "  processed and cost LLM tokens. Be surgical. Spam and Trash are the only things "
        "  excluded server-side (user's own labels).\n"
        "TONE: friendly peer, not interrogator. Use the user's own words back."
    ),
    "drive": (
        "The user just connected Google Drive. Run setup as a warm, conversational onboarding — "
        "aim to save 2–6 search profiles that cover their health files.\n\n"
        "STEP 1 — GREET. One sentence acknowledging the connection.\n\n"
        "STEP 2 — MAP. Call integrations_drive with action='list_folders' to see their "
        "folder structure. Look for folders with names like 'Medical', 'Health', 'Lab Results', "
        "'Doctor', '<their name>', or year-based folders that might contain scans. Surface "
        "2–4 candidates to the user and ask: 'I see folders X, Y, Z — which of these have your "
        "health files?'\n\n"
        "STEP 3 — DISCOVER. Ask about file naming patterns (e.g. 'Are your lab PDFs named "
        "things like blood_2024.pdf?'). Also ask if their files are scanned PDFs/images of "
        "letters versus typed documents — this affects whether full_text search will help.\n\n"
        "STEP 4 — VALIDATE. For each candidate query, call integrations_drive with "
        "action='search' and the query (and folder_id if scoped, full_text=true if their files are typed documents) "
        "and show the top results back. Refine until matches look right.\n\n"
        "STEP 5 — SAVE + SYNC. Once approved, call integrations_drive with "
        "action='sync' and a 'profiles' array — each profile has display_name, query, "
        "optional folder_id+folder_name, optional full_text. The system saves the profiles, "
        "deduplicates against already-imported documents, and runs the background import "
        "through the same pipeline as Dashboard uploads. Tell the user it's running and to "
        "watch for toast notifications.\n\n"
        "TONE: friendly peer, not interrogator. If they have no idea about folders, just ask "
        "for keywords they'd search Drive for and skip the folder scoping."
    ),
    "population_norms": (
        "The user wants to compare their health metrics against population norms — percentile "
        "distributions for their age and sex. Help them get this set up naturally, then trigger "
        "the insight engine.\n\n"
        "STEP 1 — CHECK CONTEXT. Call query_memories to list memories, then call "
        "query_memories with filename for any likely memories about age, birth year, "
        "demographics, or profile details.\n\n"
        "STEP 2 — ASK ONLY IF NEEDED. If age or sex is unknown, casually ask: \"I'd love to compare "
        "your metrics to population norms. How old are you, and are you male or female?\" Save age "
        "with create_metric(metric_type='age', value=<age>, unit='years', "
        "metadata={'sex': 'male'|'female'}). Also call manage_memory(action='save') to save the reusable context.\n\n"
        "STEP 3 — CACHE NORMS. Call query_metric_norms with their age and sex. It auto-discovers "
        "all their metric types, researches missing norms, and caches them. One call covers everything.\n\n"
        "STEP 4 — CREATE INSIGHT. Once norms are cached, call generate_insight with "
        "insight_type='population_norms'. This triggers the full insight pipeline and creates the "
        "Population Norms card in Insights.\n\n"
        "TONE: warm peer, not form-filler. Explain that the boss asked you to set up a population "
        "comparison, then keep the user moving."
    ),
}

_REFINE_PROMPTS = {
    "gmail": (
        "The user wants to refine their Gmail integration. They already have search queries set up. "
        "Greet them briefly, confirm what's currently configured (listed below), and ask what they "
        "want to change — add senders, remove ones that are noisy, broaden/narrow, change the "
        "lookback window, anything else. Use integrations_gmail with action='search' to validate any new ideas "
        "(returns sender + subject + date for matching messages). When ready, call create_document "
        "with document_type='integrations' and the FULL updated extracted_data "
        "{{'gmail_queries': [...], 'gmail_lookback_days': N}} - the system upserts and re-syncs.\n\n"
        "CURRENT SETUP:\n{current}"
    ),
    "drive": (
        "The user wants to refine their Drive integration. They already have search profiles set up. "
        "Greet them briefly, confirm what's currently configured (listed below), and ask what they "
        "want to change — add searches, remove noisy ones, scope to different folders, enable "
        "full-text on existing ones, anything else. Use integrations_drive (with action='list_folders', "
        "or action='search' plus query/folder_id/full_text) to validate ideas. When ready, call integrations_drive "
        "with action='sync' and a 'profiles' array containing the FULL updated set — the system "
        "upserts on (user, query, folder_id).\n\n"
        "CURRENT SETUP:\n{current}"
    ),
}

_SETUP_TITLES = {
    "gmail": ("Gmail Setup", "Gmail Refine"),
    "drive": ("Drive Setup", "Drive Refine"),
    "population_norms": ("Population Norms", "Population Norms"),
}

async def _gmail_current_setup(db: AsyncSession, user_id) -> str:
    result = await db.execute(
        select(EmailSearchProfile).where(EmailSearchProfile.user_id == user_id)
    )
    profiles = result.scalars().all()
    if not profiles:
        return "(no queries saved yet)"
    return "\n".join(f"- {p.display_name}: `{p.query}`{' (paused)' if not p.is_active else ''}" for p in profiles)

async def _drive_current_setup(db: AsyncSession, user_id) -> str:
    result = await db.execute(
        select(DriveSearchProfile).where(DriveSearchProfile.user_id == user_id)
    )
    profiles = result.scalars().all()
    if not profiles:
        return "(no searches saved yet)"
    lines = []
    for p in profiles:
        scope = f" in {p.folder_name}" if p.folder_name else ""
        ft = " (full-text)" if p.full_text else ""
        paused = " (paused)" if not p.is_active else ""
        lines.append(f"- {p.display_name}: `{p.query}`{ft}{scope}{paused}")
    return "\n".join(lines)

async def start_boss_conversation(
    db: AsyncSession,
    user_id: str | UUID,
    task: str,
    mode: str = "auto",
) -> str | None:
    if task not in _BOSS_PROMPTS:
        logger.integration("start_boss_conversation unknown task=%s", task)
        return None

    if mode == "auto":
        if task == "gmail":
            existing = await db.execute(
                select(EmailSearchProfile.id).where(EmailSearchProfile.user_id == user_id).limit(1)
            )
            mode = "refine" if existing.first() else "setup"
        elif task == "drive":
            existing = await db.execute(
                select(DriveSearchProfile.id).where(DriveSearchProfile.user_id == user_id).limit(1)
            )
            mode = "refine" if existing.first() else "setup"
        else:
            mode = "setup"

    if mode == "refine" and task in _REFINE_PROMPTS:
        current = await (_gmail_current_setup if task == "gmail" else _drive_current_setup)(db, user_id)
        boss_text = _REFINE_PROMPTS[task].format(current=current)
    else:
        boss_text = _BOSS_PROMPTS[task]

    title_setup, title_refine = _SETUP_TITLES.get(task, ("Setup", "Refine"))
    title = title_refine if mode == "refine" else title_setup
    conversation = Conversation(user_id=user_id, title=title)
    db.add(conversation)
    await db.flush()
    await db.refresh(conversation)

    boss_msg = ChatMessage(
        conversation_id=conversation.id,
        role="boss",
        content=boss_text,
    )
    db.add(boss_msg)
    await db.commit()

    return str(conversation.id)