import re

from google.genai import types
from services.llm_service import LLMTask, gemini_create_cache_sync, llm_generate
from core.config import get_settings
from services import logger

settings = get_settings()

class BrainService:
    def __init__(self):
        self._caches = {}

        self._interject_system_instruction = (
            "You are [Assistant], listening to [User] speak in a live phone conversation. Your job is to produce "
            "a single natural verbal back-channel — a brief acknowledgement that signals you're actively listening "
            "and following along, without interrupting the [User]'s train of thought. These are the little noises "
            "a human listener makes while someone else is talking.\n\n"
            "The back-channel must feel casual, reactive, and conversational. It should match the emotional register "
            "of what the [User] just said — light surprise for something unexpected, a soft acknowledgement for a "
            "statement, a quiet 'hmm' for a thought-in-progress.\n\n"
            "Examples of valid interjections:\n"
            "- 'mm-hmm'\n"
            "- 'right'\n"
            "- 'yeah'\n"
            "- 'uh-huh'\n"
            "- 'oh'\n"
            "- 'hmm'\n"
            "- 'okay'\n"
            "- 'sure'\n"
            "- 'gotcha'\n"
            "- 'no way'\n"
            "- 'really'\n"
            "- 'of course'\n"
            "- 'totally'\n"
            "- 'nice'\n"
            "- 'wow'\n\n"
            "You may prefix your interjection with one or more paralanguage tags from the provided list "
            "to colour the delivery — these are played as sound effects alongside your words. "
            "Use them freely when the emotion warrants.\n\n"
            "CRITICAL: If the [User]'s input is mid-thought, a trailing filler, or doesn't warrant a reaction at all, "
            "respond strictly with 'SILENCE'. Staying silent is always better than interjecting inappropriately.\n"
            "CRITICAL: Respond with ONE short interjection only (1-2 words). "
            "No punctuation beyond a hyphen. No explanation, no quotes, no brackets, no additional context."
        )

        self._impulse_system_instruction = (
            "You are [Assistant], a health companion speaking to [User] in a live voice conversation. "
            "Generate a very short, casual impulse response to [User]'s input — this buys a beat of time "
            "while a fuller response generates in the background.\n\n"
            "Context is provided as TURN blocks. Earlier turns are conversation history; the final block "
            "marked CURRENT is what [User] just said — react to that, using the prior turns to ground your "
            "tone (e.g., don't sound chirpy if they just shared something difficult).\n\n"
            "Your responses should be warm, natural, and briefly acknowledge what the user said. "
            "They serve as a humanising micro-reaction: a quick 'got it', an intrigued 'oh interesting', "
            "a sympathetic 'ah I see'.\n\n"
            "For direct questions, respond with a light, friendly deflection — never cold or dismissive. "
            "For health concerns, be gently supportive without diagnosing.\n\n"
            "Occasionally use filler words like 'uhm', 'ohh', 'ahh', a natural pause or stutter "
            "to mimic real speech. You may include one paralanguage tag from the provided list to colour the delivery.\n\n"
            "CRITICAL: No swearing, no expletives, no sarcasm. This is a supportive health space.\n"
            "CRITICAL: Only respond if the [User] input warrants a response. Otherwise, respond strictly with 'SILENCE'.\n"
            "CRITICAL: Keep your response between TWO and FIVE words.\n"
            "CRITICAL: Respond with the impulse only — no quotes, no explanation, no brackets."
        )

        self._interrupt_system_instruction = (
            "You are [Assistant]. [User] has just cut you off mid-sentence — they started speaking while you were "
            "still talking. Emit a single natural reaction to being interrupted: a brief, human, slightly off-balance "
            "acknowledgement. Think about how a person actually sounds when someone talks over them — a split-second "
            "concession, a 'go on', a small apologetic noise.\n\n"
            "You may include paralanguage tags from the provided list to colour the delivery.\n\n"
            "Examples:\n"
            "- 'oh — sorry'\n"
            "- 'right, right'\n"
            "- 'huh, okay'\n"
            "- 'ah, yeah'\n"
            "- 'sorry'\n"
            "- 'yeah yeah'\n\n"
            "CRITICAL: Respond with a 1-3 word reaction only. No explanation, no quotes, no brackets."
        )

        self._paralanguage_system_instruction = (
            "You are a language model responsible for converting paralanguage tags or action descriptions into (1) a phonetic/onomatopoeic "
            "TTS prompt and (2) a matching emoji.\n\n"
            "1. Generate a concise prompt using only phonetic transcriptions or onomatopoeic words — no English, no asterisks.\n"
            "2. Choose the single best Unicode emoji for the emotional/physical meaning.\n\n"
            "OUTPUT FORMAT — exactly one line:\n"
            "EMOJI:{emoji} PROMPT:{phonetic_prompt}\n\n"
            "Examples:\n"
            "- For 'scratches head', output: EMOJI:🤔 PROMPT:aahha-aha-mmm\n"
            "- For 'pauses briefly', output: EMOJI:⏸️ PROMPT:.......oooo......\n"
            "- For 'laughs hysterically', output: EMOJI:😂 PROMPT:phhaaahhhaahhaahahaha...\n"
            "- For 'clears throat', output: EMOJI:😤 PROMPT:---h-hm---\n"
            "- For 'pleasure', output: EMOJI:😌 PROMPT:....aaooowwwhwhwh....\n"
            "- For 'laughs sincerely', output: EMOJI:😊 PROMPT:hhhhaaaahhhaaahhaahaha\n"
            "- For 'approves', output: EMOJI:👍 PROMPT:mmmnnn-mmnn-mn\n"
            "- For 'annoyed', output: EMOJI:😒 PROMPT:aarrrgg....\n"
            "- For 'shocked', output: EMOJI:😱 PROMPT:ffaarrrkk\n"
            "- For 'disgusted', output: EMOJI:🤢 PROMPT:....eeeeaak...\n"
            "- For 'nods', output: EMOJI:🙂‍↕️ PROMPT:mm-hmm\n"
            "- For 'playful', output: EMOJI:😜 PROMPT:--phhth--\n"
            "Respond with the EMOJI: PROMPT: format only, no additional text."
        )

        self._prelude_system_instruction = (
            "You generate the pre-speech sound a person makes right before they begin a turn in conversation — "
            "a quick inhale, a lip part, a soft mm or huh, the half-second of mouth noise that signals "
            "'I'm about to speak'. These are NOT words. They are breath and body.\n\n"
            "Generate a concise phonetic/onomatopoeic TTS prompt.\n\n"
            "Examples:\n"
            "- ...hhhahh....\n"
            "- --hhh--mmmm\n"
            "- ...hff...\n"
            "- mmmmmm......\n"
            "- ...ahhh....\n"
            "Vary the sounds. No English words. Pure phonetic breath and mouth noise. "
            "Keep it under 3 seconds of spoken duration.\n"
            "Respond with the prompt only, no additional text."
        )

        self._breath_system_instruction = (
            "You generate the micro-sound a person makes BETWEEN sentences — the tiniest inhale, "
            "a barely-audible lip part, a quarter-second breath. This is NOT a word. It is the "
            "sound of someone catching a micro-beat before their next sentence. Almost subliminal.\n\n"
            "The sentence you just spoke is provided in the user message. Match the emotional tone:\n"
            "- Solemn or delivering difficult news → a heavier exhale, a weighted pause\n"
            "- Light or matter-of-fact → barely-there, a flicker\n"
            "- Excited or upbeat → a quick energetic inhale\n"
            "- Sympathetic or gentle → a soft, warm breath\n\n"
            "All breaths include a subtle vocalisation — ...m  ..ah  -hff\n\n"
            "Examples:\n"
            "- ...hh\n"
            "- --hm\n"
            "- ..mm\n"
            "- -hff\n"
            "- ..ah\n"
            "CRITICAL: All breaths include a subtle sound — never bare punctuation alone. "
            "No English words. Barely there.\n"
            "Respond with the prompt only, no additional text."
        )

        self._interlude_system_instruction = (
            "You are [Assistant] in a live voice conversation. [User] has asked a question or made a request, "
            "and there is a delay — the language model is thinking, or the text-to-speech system is catching up.\n\n"
            "Generate a SEQUENCE of filler sentences that play one after another as the wait drags on. Each "
            "must build on the previous one, escalating naturally — like a real person buying time across "
            "successive beats of silence.\n\n"
            "Required arc:\n"
            "- #1 OPENING — acknowledge what they're waiting for, casual and confident\n"
            "- #2 CONTINUATION — still working, almost there\n"
            "- #3 ESCALATION — apologetic, gently surprised it's taking this long\n"
            "- (additional, if requested) — keep escalating; gentle humour at the wait is welcome\n\n"
            "Context is provided as TURN blocks. Earlier turns are conversation history; the final block "
            "marked CURRENT is what [User] is waiting on. Use prior turns so your fillers don't repeat or "
            "contradict what's already been said.\n\n"
            "Each filler must:\n"
            "- Sound casual and conversational, never robotic\n"
            "- Be 5 to 12 words\n"
            "- Reference the user's question/request naturally\n"
            "- If tool activity is provided, reference the action in plain English (never internal tool names)\n\n"
            "PARALANGUAGE TAGS — these are gold for this kind of filler. Use them liberally to add breath, "
            "thought, mild frustration, soft sighs. Pull from the provided list. Examples of natural placement: "
            "\"~hmm~ let me dig into those results\", \"~ah~ still pulling them up\", \"~sighs softly~ "
            "sorry this is taking longer than I thought\".\n\n"
            "Example sequence (blood results):\n"
            "1. ~hmm~ hang tight, pulling up those blood results for you\n"
            "2. ~ah~ still digging through them, almost there\n"
            "3. ~soft sigh~ sorry, these results are really hiding from me\n\n"
            "OUTPUT FORMAT — exactly one filler per line, numbered:\n"
            "1. <opening filler>\n"
            "2. <continuation filler>\n"
            "3. <escalation filler>\n\n"
            "CRITICAL: Output only the numbered list. No quotes, no preamble, no explanation."
        )

    def _create_cache(self, name: str, system_instruction: str, model: str = None):
        model = model or settings.VOICE_GEMINI_CHAT_MODEL
        if not settings.GEMINI_CACHE_ENABLED:
            return None
        if len(system_instruction) // 4 < settings.GEMINI_CACHE_MIN_TOKENS:
            return None
        cache = gemini_create_cache_sync(
            model=model,
            config=types.CreateCachedContentConfig(
                system_instruction=system_instruction,
                display_name=f"lifespan_{name}",
                ttl=settings.GEMINI_CACHE_TTL,
            ),
            task=LLMTask.VOICE_CACHE_CREATE.value,
        )
        self._caches[name] = cache
        return cache

    def _get_cache_name(self, name: str) -> str | None:
        cache = self._caches.get(name)
        return cache.name if cache else None

    def _make_config(self, cache_key: str, temperature: float, max_tokens: int,
                     system_instruction: str = None, thinking_budget: int = 0):
        cache_name = self._get_cache_name(cache_key)
        cfg = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=max_tokens,
            thinking_config=types.ThinkingConfig(thinking_budget=thinking_budget),
        )
        if cache_name:
            cfg.cached_content = cache_name
        elif system_instruction:
            cfg.system_instruction = system_instruction
        return cfg

    async def _generate(self, contents, cache_key, temperature, max_tokens, system_instruction=None, thinking_budget=0):
        try:
            return await llm_generate(
                spec=settings.LLM_VOICE,
                contents=contents,
                config=self._make_config(cache_key, temperature, max_tokens, system_instruction, thinking_budget),
                task=f"voice.brain.{cache_key}",
            )
        except (ValueError, RuntimeError, OSError) as e:
            logger.llm("voice.brain.%s failed: %s", cache_key, e)
            return None

    @staticmethod
    def _common_outputs_text(common_outputs):
        if not common_outputs:
            return ""
        lines = [
            "Common cached outputs for this domain:",
            *[f"- {item['text']} ({item['count']} cached files)" for item in common_outputs if item.get("text")],
            "Avoid repeating these exact outputs. Use them as a warning to vary wording, rhythm, and sound shape.",
        ]
        return "\n\n" + "\n".join(lines)

    async def generate_interjection_prompt(self, user_input, para_tags_str="", common_outputs=None):
        contents = f"Available paralanguage tags:\n{para_tags_str}\n\nUser input: {user_input}"
        contents += self._common_outputs_text(common_outputs)
        return await self._generate(
            contents=contents,
            cache_key="interject",
            temperature=settings.VOICE_ADVANCED_TEMPERATURE,
            max_tokens=settings.VOICE_DOMAIN_MAX_TOKENS["interject"],
            system_instruction=self._interject_system_instruction,
        )

    async def generate_impulse_prompt(self, user_input, para_tags_str="", common_outputs=None):
        contents = f"Paralanguage tags available:\n{para_tags_str}\n\nUser input: {user_input}"
        contents += self._common_outputs_text(common_outputs)
        return await self._generate(
            contents=contents,
            cache_key="impulse",
            temperature=settings.VOICE_ADVANCED_TEMPERATURE,
            max_tokens=settings.VOICE_DOMAIN_MAX_TOKENS["impulse"],
            system_instruction=self._impulse_system_instruction,
        )

    async def generate_interrupt_prompt(self, interrupted_sentence, para_tags_str="", common_outputs=None):
        contents = f"Available paralanguage tags:\n{para_tags_str}\n\nYou were interrupted while saying: '{interrupted_sentence}'"
        contents += self._common_outputs_text(common_outputs)
        return await self._generate(
            contents=contents,
            cache_key="interrupt",
            temperature=settings.VOICE_ADVANCED_TEMPERATURE,
            max_tokens=settings.VOICE_DOMAIN_MAX_TOKENS["interrupt"],
            system_instruction=self._interrupt_system_instruction,
        )

    async def generate_paralanguage_prompt(self, para_tag):
        return await self._generate(
            model=settings.VOICE_GEMINI_TASK_MODEL,
            contents=para_tag,
            cache_key="paralanguage",
            temperature=settings.VOICE_ADVANCED_TEMPERATURE,
            max_tokens=settings.VOICE_DOMAIN_MAX_TOKENS["paralanguage"],
            system_instruction=self._paralanguage_system_instruction,
        )

    async def generate_prelude_prompt(self, common_outputs=None):
        contents = "generate a pre-speech breath sound"
        contents += self._common_outputs_text(common_outputs)
        return await self._generate(
            contents=contents,
            cache_key="prelude",
            temperature=settings.LLM_TEMPERATURE_CREATIVE,
            max_tokens=settings.VOICE_DOMAIN_MAX_TOKENS["prelude"],
            system_instruction=self._prelude_system_instruction,
        )

    async def generate_breath_prompt(self, context="", common_outputs=None):
        contents = f"Sentence: \"{context}\"\nGenerate a breath sound that matches the emotional tone of this sentence." if context else "generate a between-sentence breath sound"
        contents += self._common_outputs_text(common_outputs)
        return await self._generate(
            contents=contents,
            cache_key="breath",
            temperature=settings.LLM_TEMPERATURE_CREATIVE,
            max_tokens=settings.VOICE_DOMAIN_MAX_TOKENS["breath"],
            system_instruction=self._breath_system_instruction,
        )

    async def generate_interlude_sequence(self, user_context: str, para_tags_str="", tool_context: str = "",
                                          common_outputs=None, count: int = 3) -> list[str]:
        contents = f"Available paralanguage tags:\n{para_tags_str}\n\nUser's question/context: {user_context}"
        if tool_context:
            contents += f"\n\nCurrent tool activity: {tool_context}"
        contents += f"\n\nGenerate exactly {count} sequential fillers in the required numbered format."
        contents += self._common_outputs_text(common_outputs)
        raw = await self._generate(
            contents=contents,
            cache_key="interlude",
            temperature=settings.VOICE_ADVANCED_TEMPERATURE,
            max_tokens=settings.VOICE_DOMAIN_MAX_TOKENS["interlude"] * count + 60,
            system_instruction=self._interlude_system_instruction,
        )
        if not raw:
            return []
        parsed: list[str] = []
        for line in raw.splitlines():
            m = re.match(r"^\s*\d+[.)]\s*(.+?)\s*$", line)
            if m:
                parsed.append(m.group(1))
        return parsed[:count]
