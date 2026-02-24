/**
 * Hardcoded template registry mirroring data/domain/templates.yaml.
 *
 * `text` is the full extraction prompt sent to Claude (verbatim from the YAML).
 * It may contain {param} placeholders that are substituted with user input.
 *
 * When Phase 4 adds a GET /api/templates endpoint, this hook can be upgraded
 * to fetch with this constant as a fallback — no other changes needed in the
 * component layer.
 */

export interface TemplateDefinition {
  template_id: string
  name: string
  description: string
  params: string[]
  /** Full extraction prompt (verbatim from templates.yaml `text` field). */
  text: string
}

const TEMPLATES: TemplateDefinition[] = [
  {
    template_id: 'four_factor_analysis',
    name: 'Four-Factor Analysis Summary',
    description: 'Extract the complete Four-Factor Analysis for a facility: measures analyzed, factor-by-factor findings, and required controls.',
    params: ['facility'],
    text: `For {facility}, extract from the document:
1. Was a Four-Factor Analysis of potential emission reduction measures conducted?
   If so, by whom (facility owner, state agency, or both)?
2. What emission reduction measures were analyzed?
3. For each measure, what did the analysis determine regarding the four
   reasonable progress factors (cost of compliance, time necessary for
   compliance, energy and non-air quality environmental impacts, remaining
   useful life)?
4. Which measures, if any, were determined to be reasonable and necessary
   to make reasonable progress?
5. What emission limits or controls were ultimately proposed or required?
Cite the exact page and passage for each finding.`,
  },
  {
    template_id: 'bart_determination',
    name: 'BART Determination Summary',
    description: 'Extract the BART determination for a facility: pollutants addressed, statutory factors, control technologies, emission limits, and cost-effectiveness analysis.',
    params: ['facility'],
    text: `For the BART determination for {facility}, extract from the document:
1. Which pollutants are addressed?
2. What is discussed regarding each of the four statutory BART factors
   (cost of compliance, energy and non-air quality environmental impacts,
   existing pollution control technology, remaining useful life)?
3. What control technologies were considered?
4. What emission limits are proposed?
5. What is the cost-effectiveness analysis ($/ton)?
Cite the exact page and passage for each finding.`,
  },
  {
    template_id: 'reasonable_progress',
    name: 'Reasonable Progress Summary',
    description: 'Extract the reasonable progress analysis: RPGs by Class I area, comparison to URP, sources evaluated, FLM comments, and any justification for RPGs below URP.',
    params: [],
    text: `For the reasonable progress analysis, extract from the document:
1. What reasonable progress goals (RPGs) are established for each Class I area?
2. How do the RPGs compare to the Uniform Rate of Progress (URP)?
3. What sources were evaluated for additional controls?
4. Were Federal Land Manager (FLM) comments addressed? If so, how?
5. If RPGs fall below the URP, what justification does the state provide?
Cite the exact page and passage for each finding.`,
  },
  {
    template_id: 'facility_overview',
    name: 'Facility Overview',
    description: 'List all facilities in the document and summarize each: type, location, analyses conducted, proposed controls, and current status.',
    params: [],
    text: `List all facilities discussed in this document and for each one, summarize:
1. What type of facility is it and where is it located?
2. What analyses were conducted (BART, Four-Factor, other)?
3. What emission limits or controls are proposed or required?
4. What is the current status or disposition?
Cite the exact page and passage for each finding.`,
  },
  {
    template_id: 'epa_proposal',
    name: 'EPA Proposal Summary',
    description: "Extract EPA's key determinations: what is proposed or approved/disapproved, key findings, SIP elements addressed, and any conditions imposed.",
    params: [],
    text: `For this EPA proposal/final action, extract:
1. What is EPA proposing to approve or disapprove, and why?
2. What are EPA's key findings or determinations?
3. What specific elements of the state's SIP does EPA address?
4. What conditions or requirements does EPA impose, if any?
Cite the exact page and passage for each finding.`,
  },
  {
    template_id: 'response_to_comments',
    name: 'Response to Comments Summary',
    description: 'Extract comments received on a topic and how EPA responded: comments received, EPA responses, and any resulting changes.',
    params: ['topic'],
    text: `For the response to comments on {topic}:
1. What comments were received on this topic?
2. How did EPA respond to each comment?
3. Did EPA make any changes based on the comments?
Cite the exact page and passage for each finding.`,
  },
]

export interface UseTemplates {
  templates: TemplateDefinition[]
  getTemplate: (id: string) => TemplateDefinition | undefined
}

export function useTemplates(): UseTemplates {
  return {
    templates: TEMPLATES,
    getTemplate: (id: string) => TEMPLATES.find((t) => t.template_id === id),
  }
}
