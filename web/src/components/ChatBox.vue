<script setup>
import { ArrowUp, Sparkles } from 'lucide-vue-next'

defineProps({ busy: Boolean, demo: Boolean })
const draft = defineModel({ type: String, required: true })
const emit = defineEmits(['send'])

function onEnter(event) {
  if (event.isComposing) return
  event.preventDefault()
  emit('send', draft.value)
}
</script>

<template>
  <div class="bottom">
    <form class="box" @submit.prevent="emit('send', draft)">
      <textarea
        v-model="draft" placeholder="发消息，问日程或协调安排…" aria-label="输入消息"
        rows="2" maxlength="1800" @keydown.enter.exact="onEnter"
      ></textarea>
      <div>
        <span><Sparkles />{{ demo ? '示例回放' : '智能协调' }}</span>
        <button class="primary send" aria-label="发送" :disabled="busy || !draft.trim()"><ArrowUp /></button>
      </div>
    </form>
    <small>使用模拟数据，修改待办或日历前会请你确认</small>
  </div>
</template>
