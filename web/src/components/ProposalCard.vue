<script setup>
import { ArrowRight, CalendarClock } from 'lucide-vue-next'
import { pretty } from '../dates.js'

defineProps({ proposal: Object, busy: Boolean })
defineEmits(['decide', 'replan'])

const statuses = { accepted: '已执行', stale: '已失效', cancelled: '已取消' }
</script>

<template>
  <div class="proposal">
    <template v-if="proposal.kind === 'todo'">
      <strong><CalendarClock />{{ proposal.label }} · {{ proposal.title }}</strong>
      <p class="todo-review">来源 · {{ proposal.source }}</p>
      <p v-if="proposal.action !== 'add'" class="todo-review">当前 · {{ proposal.before }}</p>
      <p class="todo-review">确认后 · {{ proposal.after }}</p>
    </template>
    <template v-else>
      <strong><CalendarClock />{{ proposal.title }} · {{ pretty(proposal.day) }}</strong>
      <div class="move"><s>{{ proposal.before }}</s><ArrowRight />{{ proposal.start }}–{{ proposal.end }}</div>
    </template>
    <div v-if="proposal.status === 'pending'" class="actions">
      <button class="primary" :disabled="busy" @click="$emit('decide', 'accept')">
        {{ proposal.kind === 'todo' ? '确认' + proposal.label : '确认改期' }}
      </button>
      <button v-if="proposal.kind !== 'todo'" :disabled="busy" @click="$emit('replan')">换个时间</button>
      <button :disabled="busy" @click="$emit('decide', 'cancel')">取消</button>
    </div>
    <small v-else>{{ statuses[proposal.status] }}</small>
  </div>
</template>
