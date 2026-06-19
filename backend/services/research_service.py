"""Unified research service for supplements, medications, and diagnoses.
Rule 27: three names for ONE process. Each domain is a ResearchDomain config;
the same factory call chain builds find_canonical, research, sweep, and ORM
watchers for all three. The per-domain files (research_{supplement,medication,
diagnosis}.py) are thin re-export shims for backward compatibility."""

from models.health_record import (
    SupplementResearch, SupplementStack,
    MedicationResearch, MedicationStack,
    DiagnosisResearch, DiagnosisList,
)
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

# ── Prompt templates ──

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

DIAGNOSIS_PROMPT = """Research the medical condition/diagnosis "{name}" thoroughly. Search the web for clinical guidelines, systematic reviews, meta-analyses, and reputable sources (PubMed, NIH, WHO, Mayo Clinic, UpToDate).

Return STRICTLY valid JSON (no markdown, no commentary):

{{
  "canonical_name": "standard medical name (e.g. 'Type 2 Diabetes Mellitus', 'Major Depressive Disorder')",
  "aliases": ["common name 1", "abbreviation 1", "lay term 1"],
  "scientific_rating": "Strong|Moderate|Limited|Insufficient",
  "quick_summary": "One sentence summarising the condition. E.g. 'Type 2 Diabetes Mellitus is a chronic metabolic disorder characterized by insulin resistance and progressive beta-cell dysfunction, with well-established diagnostic criteria and treatment guidelines.'",
  "benefits": [
    {{
      "benefit": "key clinical fact or treatment approach (e.g. 'Metformin is first-line pharmacotherapy')",
      "level": "Strong|Moderate|Limited",
      "detail": "1-2 sentences on the evidence for this aspect."
    }}
  ],
  "mechanism": "2-4 sentences on pathophysiology. What are the underlying biological mechanisms? What systems are affected?",
  "formulations": [
    {{
      "form": "subtype, stage, or variant (e.g. 'HFPEF', 'Stage IIIA', 'Relapsing-remitting')",
      "rating": "Strong|Moderate|Limited|Insufficient (how well-characterized this subtype is)",
      "bioavailability": "Prevalence or population frequency of this subtype",
      "half_life": "Natural history or typical progression timeline",
      "best_for": "What distinguishes this subtype clinically — presentation, prognosis, treatment implications",
      "notes": "Any notable subtype-specific considerations"
    }}
  ],
  "typical_dosage": "NOT APPLICABLE — leave empty or provide diagnostic criteria summary instead (e.g. 'Diagnosis: HbA1c >= 6.5%, FPG >= 126 mg/dL, OGTT >= 200 mg/dL').",
  "safety": "Complications, comorbidities, disease progression risks, and mortality if untreated. What are the most common complications? What is the natural history if unmanaged?",
  "interactions": "Common comorbidities and conditions that co-occur with or complicate this diagnosis. Medication interactions are NOT the focus — instead list conditions that commonly co-exist, worsen outcomes, or alter management.",
  "research_quality": "Honest assessment of the overall evidence body for this condition. What do we know definitively? What remains debated or poorly understood? Are diagnostic criteria universally agreed upon? What big research gaps exist?",
  "summary": "2-3 paragraph markdown summary covering epidemiology, clinical presentation, diagnostic approach, treatment landscape, and prognosis. If there are competing schools of thought about management, mention them.",
  "sources": [
    {{
      "title": "Specific guideline, review, or study title",
      "url": "https://..."
    }}
  ]
}}

Evidence rating guide (for the overall condition understanding):
- Strong: well-characterized pathophysiology, clear diagnostic criteria, established treatment guidelines from major bodies
- Moderate: generally understood but some aspects debated, or diagnostic criteria vary between guidelines
- Limited: rare disease with limited research, or recently recognized condition with evolving understanding
- Insufficient: poorly understood, newly emerging, or no consensus on diagnostic criteria

IMPORTANT RULES:
- Be honest about diagnostic uncertainty. If criteria are debated, say so.
- For subtypes/variants, populate the formulations array. If the condition has clinically meaningful subtypes (stages, severity grades, genetic variants, etc.), describe them.
- List at least 3 key clinical facts as benefits if evidence exists.
- The formulations array is for subtypes/variants of the condition — NOT drug formulations.
- Sources must be real, specific references — not generic homepages.
- If you cannot find solid information, say so rather than fabricating."""

# ── Domain configs ──

_RESEARCH_DOMAIN_CONFIGS = {
    "supplement": {
        "name": "supplement",
        "category": "supplements",
        "label": "Supplement research",
        "research_model": SupplementResearch,
        "stack_model": SupplementStack,
        "stack_name_attr": "supplement_name",
        "research_scopes": {"supplements", "stack", "scorecard", "sources"},
        "prompt_template": SUPPLEMENT_PROMPT,
        "use_dosage_hints": True,
        "stack_active_filter": SupplementStack.stopped_at.is_(None),
    },
    "medication": {
        "name": "medication",
        "category": "medications",
        "label": "Medication research",
        "research_model": MedicationResearch,
        "stack_model": MedicationStack,
        "stack_name_attr": "medication_name",
        "research_scopes": {"medications", "stack", "scorecard", "sources"},
        "prompt_template": MEDICATION_PROMPT,
        "use_dosage_hints": True,
        "stack_active_filter": MedicationStack.stopped_at.is_(None),
    },
    "diagnosis": {
        "name": "diagnosis",
        "category": "diagnoses",
        "label": "Diagnosis research",
        "research_model": DiagnosisResearch,
        "stack_model": DiagnosisList,
        "stack_name_attr": "diagnosis_name",
        "research_scopes": {"diagnoses", "stack", "scorecard", "sources"},
        "prompt_template": DIAGNOSIS_PROMPT,
        "use_dosage_hints": False,
        "stack_active_filter": DiagnosisList.status == "active",
    },
}

# ── Build all services from config ──

_research_services: dict[str, dict] = {}

for _key, _cfg in _RESEARCH_DOMAIN_CONFIGS.items():
    _domain = ResearchDomain(**_cfg, post_research_hook=None)
    _domain.post_research_hook = make_link_research_identity(_domain)

    _push_cache = make_push_cache(_domain)
    _emit_changed = make_emit_changed(_domain)
    _find_canonical, _resolve_name = make_find_canonical(_domain)
    _research = make_research(_domain, _push_cache, _emit_changed)
    _get_or_research = make_get_or_research(_find_canonical, _research, _resolve_name)
    _research_for = make_research_for(_domain, _get_or_research)
    _sweep = make_sweep(_domain, _find_canonical, _research_for)
    _pending_ids = make_watchers(_domain, _research_for)

    _research_services[_cfg["category"]] = {
        "domain": _domain,
        "push_cache": _push_cache,
        "emit_changed": _emit_changed,
        "find_canonical": _find_canonical,
        "resolve_name": _resolve_name,
        "research": _research,
        "get_or_research": _get_or_research,
        "research_for": _research_for,
        "sweep": _sweep,
        "pending_ids": _pending_ids,
    }

# ── Convenience accessors ──

def _svc(category: str):
    return _research_services[category]


# Supplement exports (used by research_supplement.py shim and direct consumers)
find_canonical = _svc("supplements")["find_canonical"]
resolve_name = _svc("supplements")["resolve_name"]
research_supplement = _svc("supplements")["research"]
get_or_research = _svc("supplements")["get_or_research"]
_research_for_supplement = _svc("supplements")["research_for"]
sweep_unresearched_supplements = _svc("supplements")["sweep"]
_pending_ids_supplement = _svc("supplements")["pending_ids"]

# Medication exports
find_canonical_medication = _svc("medications")["find_canonical"]
_resolve_name_medication = _svc("medications")["resolve_name"]
research_medication = _svc("medications")["research"]
get_or_research_medication = _svc("medications")["get_or_research"]
_research_for_medication = _svc("medications")["research_for"]
sweep_unresearched_medications = _svc("medications")["sweep"]
_pending_ids_medication = _svc("medications")["pending_ids"]

# Diagnosis exports
find_canonical_diagnosis = _svc("diagnoses")["find_canonical"]
_resolve_name_diagnosis = _svc("diagnoses")["resolve_name"]
research_diagnosis = _svc("diagnoses")["research"]
get_or_research_diagnosis = _svc("diagnoses")["get_or_research"]
_research_for_diagnosis = _svc("diagnoses")["research_for"]
sweep_unresearched_diagnoses = _svc("diagnoses")["sweep"]
_pending_ids_diagnosis = _svc("diagnoses")["pending_ids"]
