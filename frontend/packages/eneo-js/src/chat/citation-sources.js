/**
 * The specialist each of an answer's references came through.
 *
 * A specialist's sources reach the orchestrating answer as ordinary reference
 * rows with the same id as in the consultation, so the consultation that
 * holds a reference id names the specialist it came via. References the
 * orchestrator found itself are absent from the map.
 */
export function specialistsByReference(consultations) {
  const byReference = new Map();
  const ambiguous = new Set();
  for (const consultation of consultations ?? []) {
    const ownIds = new Set((consultation.references ?? []).map((ref) => ref.id));
    for (const id of ownIds) {
      if (ambiguous.has(id)) continue;
      if (byReference.has(id)) {
        ambiguous.add(id);
        byReference.delete(id);
      } else byReference.set(id, consultation.assistant_name);
    }
  }
  return byReference;
}
