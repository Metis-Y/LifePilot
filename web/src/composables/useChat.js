import { ref } from 'vue'
import { cancelRun, decideProposal, getThread, sendMessage } from '../api.js'

export function useChat(refreshSchedule) {
  const thread = ref(null)
  const messages = ref([])
  const draft = ref('')
  const busy = ref(false)
  const error = ref('')
  const activity = ref({ trace: [] })

  function showActivity(meta) {
    activity.value = {
      trace: meta?.trace ?? [],
      tasks: meta?.tasks ?? [],
      memories: meta?.memories ?? [],
      tokens: meta?.tokens,
    }
  }

  function newThread() {
    thread.value = null
    messages.value = []
    draft.value = ''
    error.value = ''
    showActivity()
  }

  async function openThread(id) {
    const history = await getThread(id)
    thread.value = id
    messages.value = history
    draft.value = ''
    showActivity(history.findLast(message => message.meta?.trace)?.meta)
  }

  async function send(text, resume) {
    busy.value = true
    error.value = ''
    draft.value = ''
    const before = messages.value
    messages.value = [...before, { role: 'user', body: text }]
    showActivity()
    let result
    try {
      result = await sendMessage(thread.value, text, entry => activity.value.trace.push(entry), resume)
      thread.value = result.thread
      showActivity(result.meta)
      messages.value = await getThread(result.thread)
      await refreshSchedule(result.meta.route.day)
    } catch (err) {
      error.value = err.message
      // Don't offer to resend a message the server has already committed.
      if (!result) {
        messages.value = before
        if (!resume) draft.value = text
        await refreshSchedule()
      }
    } finally {
      busy.value = false
    }
  }

  async function continueRun(run, choice) {
    busy.value = true
    try {
      await openThread(run.thread_id)
      await send(run.question, { id: run.id, choice })
    } finally {
      busy.value = false
    }
  }

  async function discardRun(run) {
    busy.value = true
    try {
      await cancelRun(run.id)
      if (thread.value === run.thread_id) showActivity()
      await refreshSchedule()
    } finally {
      busy.value = false
    }
  }

  async function decide(proposal, decision) {
    busy.value = true
    try {
      const result = await decideProposal(proposal.id, decision)
      if (result.status === 'expired') error.value = result.message
      messages.value = await getThread(thread.value)
      await refreshSchedule(proposal.day)
    } finally {
      busy.value = false
    }
  }

  return { thread, messages, draft, busy, error, activity, showActivity, newThread, openThread, send, decide,
    continueRun, discardRun }
}
