<script setup>
import { computed } from 'vue'
import { ChevronLeft, ChevronRight, MapPin, Sparkles } from 'lucide-vue-next'
import { pretty, shift, week, weekDays } from '../dates.js'

const props = defineProps({ day: String, today: String, events: Array, busy: Boolean })
defineEmits(['choose', 'plan'])
const days = computed(() => weekDays(props.day))
</script>

<template>
  <div class="scroll schedule">
    <div class="row">
      <strong>{{ day.slice(0, 4) }} 年 {{ Number(day.slice(5, 7)) }} 月</strong>
      <div class="step">
        <button class="icon" aria-label="上一周" @click="$emit('choose', shift(day, -7))"><ChevronLeft /></button>
        <button @click="$emit('choose', today)">今天</button>
        <button class="icon" aria-label="下一周" @click="$emit('choose', shift(day, 7))"><ChevronRight /></button>
      </div>
    </div>
    <div class="days">
      <button v-for="d in days" :key="d" :class="{ current: d === day, today: d === today }" @click="$emit('choose', d)">
        <span>{{ week(d) }}</span><b>{{ Number(d.slice(-2)) }}</b>
      </button>
    </div>
    <div class="agenda-title">{{ pretty(day) }}<small>{{ events.length }} 项安排</small></div>
    <div v-for="event in events" :key="event.id" class="agenda">
      <div class="time"><b>{{ event.start_at }}</b><small>{{ event.end_at }}</small></div>
      <div class="tile" :class="event.domain">
        <strong>{{ event.title }}</strong>
        <small><MapPin />{{ event.place }}</small>
      </div>
    </div>
    <p v-if="!events.length">这天没有日程</p>
    <button v-else class="plan" :disabled="busy" @click="$emit('plan')"><Sparkles />协调当日安排</button>
  </div>
</template>
