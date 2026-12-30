<script setup>
import { BriefcaseBusiness, ChevronLeft, ChevronRight, GraduationCap, Leaf, Sparkles } from 'lucide-vue-next'
import { pretty, shift, week } from '../dates.js'

defineProps({ day: String, events: Array, busy: Boolean })
defineEmits(['choose', 'plan'])

const domains = {
  study: { label: '学习', icon: GraduationCap },
  work: { label: '工作', icon: BriefcaseBusiness },
  life: { label: '生活', icon: Leaf },
}
</script>

<template>
  <section class="scroll other">
    <div class="row">
      <h1>{{ pretty(day) }} · 星期{{ week(day) }}</h1>
      <div class="step">
        <button class="icon" aria-label="前一天" @click="$emit('choose', shift(day, -1))"><ChevronLeft /></button>
        <input type="date" aria-label="选择日期" :value="day" @change="$emit('choose', $event.target.value)">
        <button class="icon" aria-label="后一天" @click="$emit('choose', shift(day, 1))"><ChevronRight /></button>
      </div>
    </div>
    <div v-for="event in events" :key="event.id" class="eventcard">
      <span class="badge" :class="event.domain"><component :is="domains[event.domain].icon" /></span>
      <div><strong>{{ event.title }}</strong><p>{{ event.start_at }}–{{ event.end_at }}　{{ event.place }}</p></div>
      <small>{{ domains[event.domain].label }}</small>
    </div>
    <p v-if="!events.length">这天没有日程。</p>
    <button v-else class="primary action" :disabled="busy" @click="$emit('plan')"><Sparkles />协调这一天</button>
  </section>
</template>
