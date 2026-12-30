<script setup>
import { X } from 'lucide-vue-next'

defineProps({ demo: Boolean, home: Object })
defineEmits(['close'])
</script>

<template>
  <div class="modal" @click.self="$emit('close')">
    <section>
      <div class="row">
        <h2>个人空间</h2>
        <button class="icon" aria-label="关闭" @click="$emit('close')"><X /></button>
      </div>
      <p v-if="demo">当前为离线演示。日程取自本地模拟库，示例改期使用预设答案。你可以实际确认并修改本地记录。</p>
      <p v-else>已启用自选聊天模型。对话、召回的记忆和模拟日程会传给所选服务。</p>
      <p>当前数据库为 {{ home.database }}。{{ home.cache_configured ? '已配置 Redis 缓存，连接异常时直接查询数据库。' : '未启用 Redis 缓存。' }}</p>
      <p>切换模型时，在项目的 .env 文件中填写服务地址、模型名与密钥，然后重启服务。飞书未连接。</p>
      <button class="primary action" @click="$emit('close')">知道了</button>
    </section>
  </div>
</template>
