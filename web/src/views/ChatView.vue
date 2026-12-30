<script setup>
import { computed, ref, watch } from 'vue'
import { ArrowUpRight, BriefcaseBusiness, CalendarRange, GraduationCap, LoaderCircle } from 'lucide-vue-next'
import { pretty, shift, week } from '../dates.js'
import ChatBox from '../components/ChatBox.vue'
import MessageItem from '../components/MessageItem.vue'
import PendingRun from '../components/PendingRun.vue'

const props = defineProps({
  active: Boolean,
  home: Object,
  thread: String,
  messages: Array,
  busy: Boolean,
  demo: Boolean,
  progress: String,
})
const emit = defineEmits(['send', 'decide', 'inspect', 'resume', 'discard'])
const runs = computed(() => (props.home.runs || []).filter(run => !props.thread || run.thread_id === props.thread))
const waiting = computed(() => !!props.thread && !!runs.value.length)
const draft = defineModel('draft', { type: String, required: true })
const talk = ref(null)
const hour = new Date().getHours()
const greet = hour < 6 ? '夜深了' : hour < 12 ? '上午好' : hour < 18 ? '下午好' : '晚上好'

const suggestions = computed(() => {
  const { sample, today } = props.home
  const when = sample && sample !== shift(today, 1) ? sample : '明天'
  return [
    { title: '协调日程', text: '帮我协调' + when + '的安排', color: 'plan', icon: CalendarRange },
    { title: '查询课表', text: '明天有哪些课程？', color: 'study', icon: GraduationCap },
    { title: '查看工作', text: '今天有哪些会议？', color: 'work', icon: BriefcaseBusiness },
  ]
})

function scrollDown() {
  if (props.active && talk.value) talk.value.scrollTop = talk.value.scrollHeight
}

watch([() => props.messages, () => props.active, () => props.busy], scrollDown, { flush: 'post' })
defineExpose({ scrollDown })
</script>

<template>
  <section class="chat">
    <div ref="talk" class="scroll talk">
      <div v-if="!messages.length && !runs.length" class="welcome">
        <div class="hero">
          <div class="date">{{ pretty(home.today) }} · 星期{{ week(home.today) }}</div>
          <h1>{{ greet }}，<br>今天想安排什么？</h1>
        </div>
        <div class="examples">
          <button v-for="item in suggestions" :key="item.title" :disabled="busy" @click="emit('send', item.text)">
            <div><span class="badge" :class="item.color"><component :is="item.icon" /></span><ArrowUpRight /></div>
            <strong>{{ item.title }}</strong><span>{{ item.text }}</span>
          </button>
        </div>
      </div>
      <div v-else class="messages">
        <MessageItem
          v-for="(message, index) in messages" :key="message.id ?? 'pending-' + index"
          :message="message" :busy="busy || waiting"
          @inspect="emit('inspect', $event)" @replan="emit('send', '换个时间，重新规划')"
          @decide="(proposal, action) => emit('decide', proposal, action)"
        />
        <div v-if="busy" class="thinking"><LoaderCircle class="spin" />{{ progress || '正在处理' }}</div>
      </div>
      <PendingRun
        v-for="run in runs" :key="run.id" :run="run" :busy="busy"
        @resume="choice => emit('resume', run, choice)" @discard="emit('discard', run)"
      />
    </div>
    <ChatBox v-model="draft" :busy="busy || waiting" :demo="demo" @send="text => !waiting && emit('send', text)" />
  </section>
</template>
