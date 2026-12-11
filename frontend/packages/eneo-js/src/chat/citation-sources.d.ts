export type ConsultationReferencesLike = {
  assistant_name: string;
  references?: Array<{ id: string }> | null;
};

export function specialistsByReference(
  consultations: ConsultationReferencesLike[] | null | undefined
): Map<string, string>;
