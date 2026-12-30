<script setup>
defineProps({ run: Object, busy: Boolean })
const emit = defineEmits(['resume', 'discard'])
</script>

<template>
  <section class="pending-run">
    <small>未完成的请求</small>
    <p>{{ run.question }}</p>
    <strong>{{ run.waiting?.prompt || '上次执行中断，可以从已保存的进度继续。' }}</strong>
    <div>
      <button
        v-for="item in run.waiting?.choices" :key="item.id" class="choice"
        :disabled="busy" @click="emit('resume', item.id)"
      >
        {{ item.title }} · {{ item.date }} {{ item.start }}–{{ item.end }}
      </button>
      <button v-if="!run.waiting" class="choice" :disabled="busy" @click="emit('resume')">继续执行</button>
      <button :disabled="busy" @click="emit('discard')">结束任务</button>
    </div>
  </section>
</template>
