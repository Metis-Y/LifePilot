<script setup>
import { CalendarDays, Layers, MessageSquare, MessagesSquare, Plus, Settings2 } from 'lucide-vue-next'

defineProps({
  open: Boolean,
  page: String,
  busy: Boolean,
  demo: Boolean,
  threads: Array,
  thread: String,
})
defineEmits(['new-chat', 'navigate', 'open-thread', 'settings'])

const pages = [
  { name: '协调助手', icon: MessagesSquare },
  { name: '我的日历', icon: CalendarDays },
  { name: '长期记忆', icon: Layers },
]
</script>

<template>
  <aside class="nav" :class="{ open }">
    <div class="logo"><img src="/assets/logo.svg" alt="">LifePilot</div>
    <button class="primary new" :disabled="busy" @click="$emit('new-chat')"><Plus />新对话</button>
    <nav>
      <button
        v-for="item in pages" :key="item.name"
        :class="{ active: page === item.name }" @click="$emit('navigate', item.name)"
      >
        <component :is="item.icon" />{{ item.name }}
      </button>
    </nav>
    <div class="recents">
      <small>最近对话</small>
      <p v-if="!threads.length">对话会保存在这里</p>
      <div class="scroll">
        <button
          v-for="item in threads" :key="item.id" :disabled="busy"
          :class="{ selected: item.id === thread }" @click="$emit('open-thread', item.id)"
        >
          <MessageSquare /><span>{{ item.title }}</span>
        </button>
      </div>
    </div>
    <button class="profile" @click="$emit('settings')">
      <span class="avatar">我</span><span>个人空间<small>{{ demo ? '本地演示' : '模型已配置' }}</small></span><Settings2 />
    </button>
  </aside>
</template>
