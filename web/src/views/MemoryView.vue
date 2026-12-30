<script setup>
import { computed, onActivated, ref } from 'vue'
import { Bookmark, Plus } from 'lucide-vue-next'
import { getMemories, savePreference } from '../api.js'

const kinds = { semantic: '语义记忆', episodic: '情景记忆' }
const kind = ref('semantic')
const pref = ref('')
const memories = ref([])
const visible = computed(() => memories.value.filter(memory => memory.kind === kind.value))

async function refresh() {
  memories.value = await getMemories()
}

async function remember() {
  if (!pref.value.trim()) return
  await savePreference(pref.value.trim())
  pref.value = ''
  kind.value = 'semantic'
  await refresh()
}

onActivated(refresh)
defineExpose({ refresh })
</script>

<template>
  <section class="scroll other">
    <h1>个人偏好与经历</h1>
    <form class="memory" @submit.prevent="remember">
      <input v-model="pref" placeholder="添加偏好，例如周三晚上保留运动时间" maxlength="400" aria-label="偏好">
      <button class="primary" :disabled="!pref.trim()"><Plus />保存</button>
    </form>
    <div class="tabs">
      <button v-for="(label, key) in kinds" :key="key" :class="{ on: key === kind }" @click="kind = key">
        {{ label }}
      </button>
    </div>
    <div v-for="memory in visible" :key="memory.id" class="mem"><Bookmark />{{ memory.body }}</div>
  </section>
</template>
