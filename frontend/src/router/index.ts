import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import SamplingPacketView from '@/views/SamplingPacketView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/sampling_packet', name: 'sampling_packet', component: SamplingPacketView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
