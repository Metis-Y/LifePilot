<script setup>
import { ChevronRight, Workflow } from 'lucide-vue-next'
import ProposalCard from './ProposalCard.vue'

defineProps({ message: Object, busy: Boolean })
const emit = defineEmits(['inspect', 'decide', 'replan'])
</script>

<template>
  <article :class="message.role">
    <div v-if="message.role === 'assistant'" class="by"><img src="/assets/logo.svg" alt="">LifePilot</div>
    <div class="bubble">{{ message.body }}</div>
    <ProposalCard
      v-if="message.meta?.proposal" :proposal="message.meta.proposal" :busy="busy"
      @decide="emit('decide', message.meta.proposal, $event)" @replan="emit('replan')"
    />
    <button v-if="message.meta?.trace" class="inspect" @click="emit('inspect', message.meta)">
      <Workflow />查看执行轨迹 <ChevronRight />
    </button>
  </article>
</template>
