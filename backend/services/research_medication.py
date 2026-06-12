from models.health_record import MedicationResearch, MedicationStack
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

MEDICATION_PROMPT = """Research the medication "{name}" thoroughly. Search the web for clinical trials, meta-analyses, systematic reviews, prescribing guidelines, FDA/EMA labels, and reputable sources (PubMed, Cochrane, NIH, UpToDate).

Return STRICTLY valid JSON (no markdown, no commentary):

{{
  "canonical_name": "generic name (e.g. 'Atorvastatin' for Lipitor)",
  "aliases": ["brand name 1", "brand name 2", "generic synonym"],
  "scientific_rating": "Strong|Moderate|Limited|Insufficient",
  "quick_summary": "One sentence summarising the overall evidence and role. E.g. 'Atorvastatin is a first-line statin with strong evidence for LDL reduction and cardiovascular risk reduction.'",
  "benefits": [
    {{
      "benefit": "short claim (e.g. 'Reduces LDL cholesterol by 30-50%')",
      "level": "Strong|Moderate|Limited",
      "detail": "1-2 sentences on what the research shows for this specific outcome."
    }}
  ],
  "mechanism": "2-4 sentences on mechanism of action. What receptors/enzymes/pathways does it target? What's the pharmacodynamic profile?",
  "formulations": [
    {{
      "form": "route and form (e.g. 'Oral tablet', 'IV solution', 'Topical cream', 'Extended-release capsule')",
      "rating": "Strong|Moderate|Limited|Insufficient (evidence rating for THIS specific formulation)",
      "bioavailability": "Bioavailability and absorption characteristics",
      "half_life": "Elimination half-life (e.g. '~14 hours' for atorvastatin)",
      "best_for": "What clinical scenarios this formulation is best suited for",
      "notes": "Any notable differences from other formulations — cost, convenience, food effects"
    }}
  ],
  "typical_dosage": "Standard dosing from guidelines. Include starting dose, typical maintenance dose, max dose, and any dose adjustments (renal, hepatic, age). Mention different dosing for different indications.",
  "safety": "Common side effects (with incidence if known), serious adverse reactions, boxed warnings, contraindications, and populations who should avoid it. Include pregnancy category and monitoring requirements.",
  "interactions": "Known drug-drug interactions (list specific drug classes and individual drugs), drug-food interactions, and drug-condition interactions. Note CYP450 involvement if relevant.",
  "research_quality": "Honest assessment of the overall evidence body. What are the strengths? Landmark trials? What are the weaknesses? Are there gaps in long-term safety data? What controversies exist?",
  "summary": "2-3 paragraph markdown summary covering the key findings, place in therapy, consensus view, and practical takeaways. If this is first-line vs second-line vs reserved for specific populations, state that clearly.",
  "sources": [
    {{
      "title": "Specific study, guideline, or authoritative review title",
      "url": "https://..."
    }}
  ]
}}

Evidence rating guide:
- Strong: first-line per major guidelines, multiple large RCTs and/or meta-analyses confirm benefit
- Moderate: established therapy but not first-line, or some conflicting evidence exists
- Limited: narrow indication, mostly observational data, or small underpowered trials
- Insufficient: experimental, very limited evidence, or evidence contradicts use

IMPORTANT RULES:
- Be ruthlessly honest about the evidence. If a medication has safety concerns or limited efficacy, say so.
- For each benefit claim, tie the level to actual study quality, not marketing.
- List at least 3 benefits if evidence exists for them.
- CRITICAL: If this medication exists in multiple formulations that differ clinically (IR vs ER, oral vs IV, different salts), populate the formulations array comparing them.
- Sources must be real, specific papers or guidelines — not generic homepages.
- If you cannot find solid information, say so rather than fabricating."""

_domain = ResearchDomain(
    name="medication",
    category="medications",
    label="Medication research",
    research_model=MedicationResearch,
    stack_model=MedicationStack,
    stack_name_attr="medication_name",
    research_scopes={"medications", "stack", "scorecard", "sources"},
    prompt_template=MEDICATION_PROMPT,
    use_dosage_hints=True,
    stack_active_filter=MedicationStack.stopped_at.is_(None),
    post_research_hook=None,
)
_domain.post_research_hook = make_link_research_identity(_domain)

push_cache = make_push_cache(_domain)
emit_changed = make_emit_changed(_domain)

find_canonical, resolve_name = make_find_canonical(_domain)
research_medication = make_research(_domain, push_cache, emit_changed)
get_or_research = make_get_or_research(find_canonical, research_medication, resolve_name)
_research_for_medication = make_research_for(_domain, get_or_research)
sweep_unresearched_medications = make_sweep(_domain, find_canonical, _research_for_medication)
_pending_ids = make_watchers(_domain, _research_for_medication)