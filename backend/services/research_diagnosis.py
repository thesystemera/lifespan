from models.health_record import DiagnosisResearch, DiagnosisList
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

_domain = ResearchDomain(
    name="diagnosis",
    category="diagnoses",
    label="Diagnosis research",
    research_model=DiagnosisResearch,
    stack_model=DiagnosisList,
    stack_name_attr="diagnosis_name",
    research_scopes={"diagnoses", "stack", "scorecard", "sources"},
    prompt_template=DIAGNOSIS_PROMPT,
    use_dosage_hints=False,
    stack_active_filter=DiagnosisList.status == "active",
    post_research_hook=None,
)
_domain.post_research_hook = make_link_research_identity(_domain)

push_cache = make_push_cache(_domain)
emit_changed = make_emit_changed(_domain)

find_canonical, resolve_name = make_find_canonical(_domain)
research_diagnosis = make_research(_domain, push_cache, emit_changed)
get_or_research = make_get_or_research(find_canonical, research_diagnosis, resolve_name)
_research_for_diagnosis = make_research_for(_domain, get_or_research)
sweep_unresearched_diagnoses = make_sweep(_domain, find_canonical, _research_for_diagnosis)
_pending_ids = make_watchers(_domain, _research_for_diagnosis)