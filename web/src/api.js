async function request(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
  const response = await fetch('/api/' + path, options)
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))).detail
    throw new Error(typeof detail === 'string' ? detail : '请求失败，请检查输入或重试')
  }
  return response
}

async function json(path, body) {
  return (await request(path, body)).json()
}

export const getHome = () => json('home')
export const getEvents = day => json('events/' + day)
export const getMemories = () => json('memories')
export const savePreference = body => json('memories', { body })
export const getThread = id => json('chat/' + id)
export const decideProposal = (id, decision) => json('proposals/' + id, { decision })
export const cancelRun = id => json('runs/' + id + '/cancel', {})

export async function sendMessage(thread, question, onTrace, resume) {
  const response = resume
    ? await request('runs/' + resume.id + '/resume', { choice: resume.choice })
    : await request('chat', { thread, question })
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let pending = ''
  let result
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      const blocks = (pending + value).split(/\r?\n\r?\n/)
      pending = blocks.pop()
      for (const block of blocks) {
        const [event, data] = block.split(/\r?\n/)
        if (!event.startsWith('event:') || !data?.startsWith('data:')) continue
        const name = event.slice(6).trim()
        const payload = JSON.parse(data.slice(5))
        if (name === 'error') throw new Error(payload)
        if (name === 'trace') onTrace(payload)
        if (name === 'result') result = payload
      }
    }
    if (!result) throw new Error('连接中断，请查看最近对话')
    return result
  } finally {
    reader.releaseLock()
  }
}
