<script setup>
defineProps({ activity: Object })
// Saved conversations from before the rename still use the old role ID.
const roles = { work: '工作', life: '生活', study: '学习', coordination: '协调', schedule: '协调' }
const statuses = { pending: '待执行', success: '完成', waiting: '待选择', failed: '失败', blocked: '被阻塞' }
</script>

<template>
  <div class="scroll trace">
    <p v-if="!activity.trace.length">发起一次对话，这里会显示各 Agent 的调用顺序与用时。</p>
    <div v-if="activity.tasks?.length" class="plan-steps">
      <strong>任务依赖</strong>
      <div v-for="task in activity.tasks" :key="task.id">
        <span>{{ task.id }} · {{ task.notice ? '组会通知' : roles[task.agent] }}</span>
        <span :class="task.status">{{ statuses[task.status] }}</span>
        <small>{{ task.needs.length ? '依赖 ' + task.needs.join('、') : '可直接执行' }}
          {{ task.day ? ' · ' + task.day : '' }}{{ task.read_count ? ' · 调用 ' + task.read_count + ' 次' : '' }}</small>
      </div>
    </div>
    <div v-for="(entry, index) in activity.trace" :key="index" class="line">
      <strong>{{ entry.node === '日程 Agent' ? 'Coordination Agent' : entry.node }}</strong>
      <small>{{ entry.ms }} ms</small><p>{{ entry.detail }}</p>
    </div>
    <p v-if="activity.tokens != null">共 {{ activity.tokens }} Tokens</p>
    <details v-if="activity.memories?.length">
      <summary>召回 {{ activity.memories.length }} 条记忆</summary>
      <p v-for="memory in activity.memories" :key="memory.id">{{ memory.body }}</p>
    </details>
  </div>
</template>
