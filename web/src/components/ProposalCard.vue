<script setup>
import { ArrowRight, CalendarClock } from 'lucide-vue-next'
import { pretty } from '../dates.js'

defineProps({ proposal: Object, busy: Boolean })
defineEmits(['decide', 'replan'])

const statuses = { accepted: '已执行', stale: '已失效', cancelled: '已取消' }
</script>

<template>
  <div class="proposal">
    <strong><CalendarClock />{{ proposal.title }} · {{ pretty(proposal.day) }}</strong>
    <div class="move"><s>{{ proposal.before }}</s><ArrowRight />{{ proposal.start }}–{{ proposal.end }}</div>
    <div v-if="proposal.status === 'pending'" class="actions">
      <button class="primary" :disabled="busy" @click="$emit('decide', 'accept')">确认改期</button>
      <button :disabled="busy" @click="$emit('replan')">换个时间</button>
      <button :disabled="busy" @click="$emit('decide', 'cancel')">取消</button>
    </div>
    <small v-else>{{ statuses[proposal.status] }}</small>
  </div>
</template>
