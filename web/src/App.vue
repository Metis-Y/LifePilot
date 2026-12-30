<script setup>
import { computed, onErrorCaptured, onMounted, ref, useTemplateRef } from 'vue'
import { Menu, PanelRight, X } from 'lucide-vue-next'
import { getHome, getEvents } from './api.js'
import { useChat } from './composables/useChat.js'
import Sidebar from './components/Sidebar.vue'
import SettingsDialog from './components/SettingsDialog.vue'
import AgendaPanel from './components/AgendaPanel.vue'
import AgentTrace from './components/AgentTrace.vue'
import ChatView from './views/ChatView.vue'
import CalendarView from './views/CalendarView.vue'
import MemoryView from './views/MemoryView.vue'

const page = ref('协调助手')
const chatView = useTemplateRef('chatView')
const memoryView = useTemplateRef('memoryView')
const tab = ref('日程')
const menu = ref(false)
const panel = ref(false)
const settings = ref(false)
const home = ref({})
const demo = computed(() => home.value.mode !== 'model')
const day = ref('')
const events = ref([])

async function refreshHome() {
  home.value = await getHome()
}

async function chooseDay(date) {
  if (!date) return
  day.value = date
  const items = await getEvents(date)
  if (day.value === date) events.value = items
}

function refreshSchedule(date) {
  return Promise.all([refreshHome(), chooseDay(date)])
}

const {
  thread, messages, draft, busy, error, activity, showActivity,
  newThread, openThread, send, decide, continueRun, discardRun,
} = useChat(refreshSchedule)

function closeDrawers() {
  menu.value = false
  panel.value = false
}

function navigate(target) {
  closeDrawers()
  if (target === '我的日历') tab.value = '日程'
  if (target === page.value) {
    if (target === '长期记忆') return memoryView.value?.refresh()
    if (target === '协调助手') chatView.value?.scrollDown()
  }
  page.value = target
}

function startChat() {
  if (busy.value) return
  newThread()
  tab.value = '日程'
  navigate('协调助手')
}

async function resumeChat(id) {
  if (busy.value) return
  await openThread(id)
  navigate('协调助手')
}

function inspect(meta) {
  showActivity(meta)
  tab.value = '执行轨迹'
  panel.value = window.innerWidth <= 1050
}

function submit(text) {
  if (busy.value || !text.trim()) return
  tab.value = '执行轨迹'
  navigate('协调助手')
  return send(text.trim())
}

function planDay() {
  return submit('帮我协调 ' + day.value + ' 的安排')
}

function resumeRun(run, choice) {
  if (busy.value) return
  tab.value = '执行轨迹'
  return continueRun(run, choice)
}

async function onDecision(proposal, decision) {
  if (busy.value) return
  await decide(proposal, decision)
  tab.value = '日程'
}

function connectionError() {
  error.value = '连接失败，请检查本地服务后重试'
  return false
}

onErrorCaptured(connectionError)
onMounted(async () => {
  try {
    await refreshHome()
    await chooseDay(home.value.today)
  } catch {
    connectionError()
  }
})
</script>

<template>
  <div v-if="menu || panel" class="veil" @click="closeDrawers"></div>
  <Sidebar
    :open="menu" :page="page" :busy="busy" :demo="demo"
    :threads="home.threads || []" :thread="thread"
    @navigate="navigate" @new-chat="startChat" @open-thread="resumeChat"
    @settings="settings = true; menu = false"
  />

  <main>
    <header>
      <button class="icon mobile" aria-label="导航" @click="menu = true"><Menu /></button>
      <h2>{{ page }}</h2>
      <button class="mode" @click="settings = true"><i></i>{{ demo ? '离线演示' : '模型模式' }}</button>
      <button class="icon compact" aria-label="打开侧栏" @click="panel = true"><PanelRight /></button>
    </header>

    <ChatView
      ref="chatView" v-show="page === '协调助手'" v-model:draft="draft"
      :active="page === '协调助手'" :busy="busy" :demo="demo" :home="home"
      :thread="thread" :messages="messages" :progress="activity.trace.at(-1)?.detail"
      @resume="resumeRun" @discard="discardRun"
      @send="submit" @decide="onDecision" @inspect="inspect"
    />
    <CalendarView
      v-if="page === '我的日历'" :day="day" :events="events" :busy="busy"
      @choose="chooseDay" @plan="planDay"
    />
    <KeepAlive>
      <MemoryView v-if="page === '长期记忆'" ref="memoryView" />
    </KeepAlive>
  </main>

  <aside class="rail" :class="{ open: panel }">
    <div class="tabs">
      <button v-for="name in ['日程', '执行轨迹']" :key="name" :class="{ on: tab === name }" @click="tab = name">
        {{ name }}
      </button>
      <button class="compact icon" aria-label="关闭" @click="panel = false"><X /></button>
    </div>
    <AgendaPanel
      v-if="tab === '日程'" :day="day" :today="home.today" :events="events" :busy="busy"
      @choose="chooseDay" @plan="planDay"
    />
    <AgentTrace v-else :activity="activity" />
  </aside>
  <SettingsDialog v-if="settings" :demo="demo" :home="home" @close="settings = false" />
  <button v-if="error" class="toast" @click="error = ''">{{ error }}<X /></button>
</template>
