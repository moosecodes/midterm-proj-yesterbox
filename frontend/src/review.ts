import type { Assessment, Message } from './api'

export type ReviewItem = { message: Message; assessment: Assessment }
export type Priority = 'high' | 'medium' | 'low'
const order: Record<Priority, number> = { high: 0, medium: 1, low: 2 }

export function reviewQueue(messages: Message[], assessments: Assessment[]): ReviewItem[] {
  const map = new Map(messages.map((message) => [message.message_id, message]))
  return assessments
    .filter((assessment) => assessment.needs_reply === true && map.has(assessment.message_id))
    .map((assessment) => ({ message: map.get(assessment.message_id)!, assessment }))
    .sort(
      (a, b) =>
        (order[a.assessment.priority.toLowerCase() as Priority] ?? 3) -
        (order[b.assessment.priority.toLowerCase() as Priority] ?? 3),
    )
}

export function assessmentCoverage(messages: Message[], assessments: Assessment[]) {
  const ids = new Set(messages.map((message) => message.message_id))
  const assessed = new Set(
    assessments.filter((a) => ids.has(a.message_id)).map((a) => a.message_id),
  )
  return {
    assessed: assessed.size,
    total: ids.size,
    unassessed: Math.max(0, ids.size - assessed.size),
  }
}

export function getPriorityTotals(messages: Message[], assessments: Assessment[]) {
  const ids = new Set(messages.map((message) => message.message_id))
  return {
    high: assessments.filter((a) => ids.has(a.message_id) && a.priority.toLowerCase() === 'high')
      .length,
    medium: assessments.filter(
      (a) => ids.has(a.message_id) && a.priority.toLowerCase() === 'medium',
    ).length,
    low: assessments.filter((a) => ids.has(a.message_id) && a.priority.toLowerCase() === 'low')
      .length,
  }
}
