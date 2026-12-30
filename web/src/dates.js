// Use local noon so a date never shifts when formatted in another time zone.
const dateOf = day => new Date(day + 'T12:00:00')

export function shift(day, count) {
  const date = dateOf(day)
  date.setDate(date.getDate() + count)
  return [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, '0'),
    String(date.getDate()).padStart(2, '0'),
  ].join('-')
}

export function weekDays(day) {
  if (!day) return []
  const offset = (dateOf(day).getDay() + 6) % 7
  return Array.from({ length: 7 }, (_, i) => shift(day, i - offset))
}

export const week = day => day ? '日一二三四五六'[dateOf(day).getDay()] : ''
export const pretty = day => day ? Number(day.slice(5, 7)) + '月' + Number(day.slice(-2)) + '日' : ''
