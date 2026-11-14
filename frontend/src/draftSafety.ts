/** In-memory guards for asynchronous draft previews and explicit Gmail approvals.
 * UI may navigate freely while a preview runs; completed stale previews are ignored.
 * A Gmail write pins the email context until its promise settles.
 */
export function createDraftSafety() {
  let selected: string | null = null
  let previewRevision = 0
  let previewPending = false
  let saving = false

  return {
    select(messageId: string | null): boolean {
      if (saving) return false
      selected = messageId
      previewRevision += 1
      previewPending = false
      return true
    },
    beginPreview(messageId: string): number | null {
      if (saving || previewPending || selected !== messageId) return null
      previewPending = true
      previewRevision += 1
      return previewRevision
    },
    isCurrentPreview(messageId: string, revision: number): boolean {
      return selected === messageId && previewRevision === revision && previewPending
    },
    acceptsPreview(messageId: string, revision: number, responseMessageId: string): boolean {
      return responseMessageId === messageId && this.isCurrentPreview(messageId, revision)
    },
    finishPreview(messageId: string, revision: number): boolean {
      if (!this.isCurrentPreview(messageId, revision)) return false
      previewPending = false
      return true
    },
    beginSave(messageId: string): boolean {
      if (saving || previewPending || selected !== messageId) return false
      saving = true
      return true
    },
    finishSave(messageId: string): void {
      if (saving && selected === messageId) saving = false
    },
    isSelected(messageId: string): boolean {
      return selected === messageId
    },
    isSaving(): boolean {
      return saving
    },
  }
}
