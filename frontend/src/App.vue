<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">水域生态巡护记录</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">巡护员、监测员和河长在移动端中记录水域生态巡护路线、水质采样与岸线变化，支持离线工作、断网回传和现场照片归档。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "随行采样包", path: "/sampling_packet" }, { label: "巡护路线", path: "/patrol_route" }, { label: "水质采样", path: "/water_sample" }, { label: "岸线变化", path: "/bankline" }, { label: "物种观察", path: "/species" }, { label: "气象观测", path: "/weather" }, { label: "现场影像", path: "/photo" }, { label: "污染事件", path: "/pollution" }, { label: "监测设备", path: "/device" }, { label: "离线同步", path: "/offline_sync" }, { label: "任务派发", path: "/dispatch" }, { label: "月度简报", path: "/report" }, { label: "整改督办", path: "/rectify" }, { label: "季度评估", path: "/season_report" }, { label: "本底调查", path: "/baseline" }, { label: "预警阈值", path: "/warning" }, { label: "巡护船艇", path: "/vehicle" }, { label: "协调会议", path: "/meeting" }, { label: "界桩标识", path: "/marker" }]
</script>
