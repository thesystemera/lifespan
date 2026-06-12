from models.health_record import SupplementResearch, SupplementStack
from services.research_base import (
    ResearchDomain,
    make_find_canonical,
    make_push_cache,
    make_emit_changed,
    make_research,
    make_get_or_research,
    make_research_for,
    make_sweep,
    make_watchers,
    make_link_research_identity,
)

SUPPLEMENT_PROMPT = """Research the supplement "{name}" thoroughly. Search the web for clinical trials, meta-analyses, systematic reviews, and reputable health sources (Examine.com, PubMed, Cochrane, NIH).

Return STRICTLY valid JSON (no markdown, no commentary):

{{
  "canonical_name": "standard scientific name (e.g. 'Ascorbic Acid' for Vitamin C)",
  "aliases": ["common name 1", "common name 2"],
  "scientific_rating": "Strong|Moderate|Limited|Insufficient",
  "quick_summary": "One sentence summarising the overall evidence. E.g. 'Vitamin C has strong evidence for immune support and moderate evidence for cold duration reduction, but limited evidence for cancer prevention.'",
  "benefits": [
    {{
      "benefit": "short claim (e.g. 'Reduces common cold duration')",
      "level": "Strong|Moderate|Limited",
      "detail": "1-2 sentences on what the research shows for this specific claim."
    }}
  ],
  "mechanism": "2-4 sentences on how it works biologically. What pathways does it affect? What's the proposed mechanism of action?",
  "formulations": [
    {{
      "form": "name of this specific form (e.g. 'MK-7', 'MK-4', 'magnesium glycinate', 'magnesium oxide')",
      "rating": "Strong|Moderate|Limited|Insufficient (evidence rating for THIS specific form)",
      "bioavailability": "How well this form is absorbed and utilised compared to others",
      "half_life": "Elimination half-life if known (e.g. '~3 days' for MK-7, '~1-2 hours' for MK-4)",
      "best_for": "What health outcomes this form is best suited for based on evidence",
      "notes": "Any notable differences from other forms — cost, studied populations, tissue distribution"
    }}
  ],
  "typical_dosage": "Studied dosage ranges from clinical research. Include units. Mention what different doses are used for (e.g. '500-1000mg/day for general health, 2000-4000mg/day during illness'). If dosing differs by form, note that.",
  "dosage_tiers": [
    {{
      "purpose": "What this dose is for (e.g. 'general health', 'athletic performance', 'cognitive enhancement', 'sleep quality', 'deficiency correction')",
      "dose": "Specific dose with units (e.g. '5g/day', '200-400mg before bed', '10g split across 2 doses')",
      "evidence_level": "Strong|Moderate|Limited|Anecdotal — rate the evidence for THIS specific dose-purpose pairing",
      "notes": "Brief context. For clinical doses: cite study populations. For enthusiast doses: be honest about the evidence gap. E.g. 'Standard 5g/day saturates muscle stores; 10g/day is used in nootropic communities for cognitive effects but clinical evidence is limited to small studies on sleep-deprived populations.'"
    }}
  ],
  "practical_protocol": {{
    "timing": "Best time of day to take: morning, evening, before bed, upon waking, split across day, post-workout, with first meal, any time. Include WHY (e.g. 'morning — mildly stimulating, can disrupt sleep if taken late').",
    "with_food": "with food|empty stomach|with fatty meal|with carb meal|doesn't matter|away from meals. Include the reason (e.g. 'with fatty meal — fat-soluble, absorption drops ~50% without dietary fat').",
    "absorption_tips": ["Specific, actionable tips to improve absorption or effectiveness. E.g. 'Take with black pepper (piperine) — increases curcumin absorption 2000%', 'Avoid taking within 2 hours of calcium-rich foods — competes for absorption', 'Take with vitamin C to enhance absorption', 'Split doses above 500mg — absorption saturates at higher single doses'."],
    "stack_synergies": ["Supplements this pairs well with and why. E.g. 'Pairs well with magnesium — required for vitamin D activation pathway', 'Take with vitamin C — improves non-heme iron absorption 3-6x', 'Synergistic with CoQ10 for mitochondrial support'. Leave empty array if no notable synergies."],
    "contraindicated_combinations": ["Supplements or medications to avoid taking at the same time and why. E.g. 'Do not take within 4 hours of thyroid medication — impairs absorption', 'Avoid taking with zinc at the same time — competes for absorption (space 2 hours apart)'. Leave empty array if none."],
    "cycle_notes": "If this supplement benefits from cycling (on/off periods), describe the typical protocol. E.g. '5 days on, 2 days off to prevent tolerance'. If cycling is not relevant, say 'No cycling needed.'"
  }},
  "safety": "Known side effects, toxicity thresholds, contraindications, and populations who should avoid it. Include the no-observed-adverse-effect level (NOAEL) if established.",
  "interactions": "Known interactions with medications, other supplements, or medical conditions. List specific drug classes or supplements if known.",
  "research_quality": "Honest assessment of the overall research body. What are the strengths? What are the weaknesses? Are studies small, short-term, industry-funded, conflicting? What big questions remain unanswered?",
  "summary": "2-3 paragraph markdown summary covering the key findings, consensus view, and practical takeaways. If different forms have materially different evidence, call that out prominently.",
  "sources": [
    {{
      "title": "Specific study or authoritative review title",
      "url": "https://..."
    }}
  ]
}}

Evidence rating guide:
- Strong: multiple large RCTs and/or meta-analyses consistently confirm benefit
- Moderate: some RCT evidence exists but results are mixed, or studies are small
- Limited: mostly in vitro, animal studies, observational data, or small underpowered human trials
- Insufficient: anecdotal, no meaningful clinical evidence, or evidence contradicts claims

IMPORTANT RULES:
- Be ruthlessly honest. If something is overhyped or the evidence is weak, say so clearly.
- If a supplement is mostly marketing hype with no real science, rate it Insufficient and explain why.
- For each benefit claim, tie the level to actual study quality, not marketing claims.
- List at least 3 benefits if evidence exists for them.
- CRITICAL: If this supplement exists in multiple forms that differ clinically (e.g. MK-4 vs MK-7, magnesium oxide vs glycinate vs citrate, methylcobalamin vs cyanocobalamin), populate the formulations array comparing them. Different forms often have different evidence profiles, bioavailability, and half-lives — this is clinically important. Rate each form separately.
- If all forms are essentially equivalent, the formulations array can contain a single entry or be empty.
- Sources must be real, specific papers or reviews — not generic homepages.
- If you cannot find solid information, say so rather than fabricating."""

_domain = ResearchDomain(
    name="supplement",
    category="supplements",
    label="Supplement research",
    research_model=SupplementResearch,
    stack_model=SupplementStack,
    stack_name_attr="supplement_name",
    research_scopes={"supplements", "stack", "scorecard", "sources"},
    prompt_template=SUPPLEMENT_PROMPT,
    use_dosage_hints=True,
    stack_active_filter=SupplementStack.stopped_at.is_(None),
    post_research_hook=None,
)
_domain.post_research_hook = make_link_research_identity(_domain)

push_cache = make_push_cache(_domain)
emit_changed = make_emit_changed(_domain)

find_canonical, resolve_name = make_find_canonical(_domain)
research_supplement = make_research(_domain, push_cache, emit_changed)
get_or_research = make_get_or_research(find_canonical, research_supplement, resolve_name)
_research_for_supplement = make_research_for(_domain, get_or_research)
sweep_unresearched_supplements = make_sweep(_domain, find_canonical, _research_for_supplement)
_pending_ids = make_watchers(_domain, _research_for_supplement)