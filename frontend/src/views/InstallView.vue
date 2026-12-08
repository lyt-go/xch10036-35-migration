<template>
  <section class="page install-page" data-testid="install-page">
    <header class="page-head">
      <div>
        <h2>安装期迁移视图</h2>
        <p class="page-desc">
          传感器编号只标识设备；每轮实际安装是一条独立安装期，保留自己的期次、当时位置和归属。
          历史采集单只认安装引用，不按编号的当前地址反推。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="install-reload" type="button" @click="loadAll">刷新安装期</button>
      </div>
    </header>

    <p v-if="state === 'error'" class="error-text" role="alert">
      {{ errorMessage }} <button class="btn" type="button" @click="loadAll">重试</button>
    </p>
    <p v-else-if="state === 'loading'" role="status">正在读取安装期视图…</p>

    <div v-if="state === 'ready'" class="migration-note" data-testid="migration-note">
      <span class="tag">迁移原则</span>
      旧采集单保留原传感器编号和日期；历史安装身份不能从当前地址反推；
      新部署保留独立的期次和归属；同时期有歧义的采样仍在待核。
    </div>

    <div v-if="state === 'ready'" class="table-scroll">
      <table class="data-table">
        <thead>
          <tr>
            <th>安装期</th><th>传感器编号</th><th>期次</th><th>当时位置</th>
            <th>安装起止</th><th>状态</th><th>已受理确认</th><th>待核</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="install in installs"
            :key="install.install_code"
            :data-testid="`install-${install.install_code}`"
          >
            <td>{{ install.install_code }}</td>
            <td>{{ install.sensor_no }}</td>
            <td>第 {{ install.install_seq }} 轮</td>
            <td>{{ install.install_position }}</td>
            <td>{{ install.install_start || '未定' }} ~ {{ install.install_end || '在装' }}</td>
            <td>{{ install.status }}</td>
            <td>{{ install.confirmation_no || '—' }}</td>
            <td>{{ install.pending_review }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="state === 'ready' && unattached.length" class="pending-box" data-testid="unattached-box">
      <h4>时期未明确的采样（仍在待核）</h4>
      <p class="page-desc">
        这些采集单只有原编号和日期，迁移时没有安装引用；时期确认前不进入任何安装期的校验清单。
      </p>
      <ul>
        <li v-for="sample in unattached" :key="sample.sample_no" :data-testid="`unattached-${sample.sample_no}`">
          {{ sample.sample_no }} · 原编号 {{ sample.legacy_sensor_no }} · 采集 {{ sample.sample_date }} · {{ sample.binding_status }}
        </li>
      </ul>
    </div>

    <div v-if="state === 'ready'" class="work-grid">
      <article class="work-card" data-testid="legacy-card">
        <h3>历史应变核定（旧安装期）</h3>
        <p class="page-desc">
          从旧端已受理的旧受理号出发，按当时归属给历史采集单签收，出独立回执。
          同号新设备后来的读数不会算到这个位置。
        </p>
        <form class="work-form" @submit.prevent="submitLegacy">
          <label>
            <span>安装期</span>
            <select v-model="legacy.install_code" data-testid="legacy-install">
              <option v-for="install in closedInstalls" :key="install.install_code" :value="install.install_code">
                {{ install.install_code }} · {{ install.install_position }}
              </option>
            </select>
          </label>
          <label>
            <span>历史采集单</span>
            <select v-model="legacy.sample_no" data-testid="legacy-sample">
              <option v-for="sample in legacySamples" :key="sample.sample_no" :value="sample.sample_no">
                {{ sample.sample_no }} · {{ sample.sample_date }}
              </option>
            </select>
          </label>
          <label>
            <span>校验员</span>
            <input v-model="legacy.operator" data-testid="legacy-operator" />
          </label>
          <label>
            <span>请求号</span>
            <input v-model="legacy.client_req_no" data-testid="legacy-request" placeholder="重复提交只记一次" />
          </label>
          <button class="btn primary" data-testid="legacy-submit" type="submit" :disabled="busy">
            出具历史应变回执
          </button>
        </form>
        <div v-if="legacyView" class="detail-box" data-testid="legacy-detail">
          <p>
            <strong>{{ legacyView.install_code }}</strong> · {{ legacyView.install_position }}
            · 当期位置不随当前地址变化
          </p>
          <p>
            旧受理号：
            <code data-testid="legacy-confirm-no">{{ legacyView.legacy_confirmation?.confirmation_no || '无' }}</code>
            <span v-if="legacyView.sync_attempts?.length" class="sync-warn" data-testid="legacy-sync">
              同步到待校验清单：{{ legacyView.sync_attempts[0].outcome }}（{{ legacyView.sync_attempts[0].message }}）
            </span>
          </p>
          <p>历史采集单原样保留：{{ legacyView.samples.map((s) => `${s.sample_no}@${s.sample_date}`).join('、') || '—' }}</p>
        </div>
      </article>

      <article class="work-card" data-testid="new-install-card">
        <h3>新安装期确认与位移读数</h3>
        <p class="page-desc">
          新一轮部署确认后落入应变待校验清单，确认号归本轮；位移读数用本轮确认号办理，
          不借旧安装期的受理号。
        </p>
        <form class="work-form" @submit.prevent="submitConfirm">
          <label>
            <span>新安装期</span>
            <select v-model="confirm.install_code" data-testid="confirm-install">
              <option v-for="install in openInstalls" :key="install.install_code" :value="install.install_code">
                {{ install.install_code }} · {{ install.install_position }}
              </option>
            </select>
          </label>
          <label>
            <span>部署责任人</span>
            <input v-model="confirm.operator" data-testid="confirm-operator" />
          </label>
          <label>
            <span>请求号</span>
            <input v-model="confirm.client_req_no" data-testid="confirm-request" placeholder="中断后重试仍只记一次" />
          </label>
          <button class="btn primary" data-testid="confirm-submit" type="submit" :disabled="busy">
            确认本轮安装
          </button>
        </form>
        <p v-if="confirmReceipt" class="receipt-line" data-testid="confirm-receipt">
          确认回执：<code>{{ confirmReceipt.confirmation_no }}</code>（{{ confirmReceipt.message }}）
        </p>

        <form class="work-form" @submit.prevent="submitDisplacement">
          <label>
            <span>位移记录</span>
            <input v-model="displacement.record_no" data-testid="displacement-record" placeholder="DISP-003" />
          </label>
          <label>
            <span>校验员</span>
            <input v-model="displacement.operator" data-testid="displacement-operator" />
          </label>
          <label>
            <span>请求号</span>
            <input v-model="displacement.client_req_no" data-testid="displacement-request" />
          </label>
          <button class="btn primary" data-testid="displacement-submit" type="submit" :disabled="busy">
            办理本轮位移读数
          </button>
        </form>
        <p v-if="displacementReceipt" class="receipt-line" data-testid="displacement-receipt">
          位移回执：<code>{{ displacementReceipt.receipt_no }}</code>
          （核验依据 {{ displacementReceipt.verification_ref }}）
        </p>
      </article>
    </div>

    <div v-if="state === 'ready'" class="result-panel" data-testid="result-panel">
      <h4>办理回执</h4>
      <p v-if="!receipts.length" class="cross-empty">还没有本轮回执。</p>
      <ul>
        <li v-for="item in receipts" :key="item.key" :data-testid="`receipt-${item.key}`">
          <span class="tag">{{ item.kind }}</span>
          <code>{{ item.receipt_no }}</code>
          · 安装期 {{ item.install_code }}
          · 核验依据 {{ item.verification_ref || '—' }}
          · {{ item.action }}
        </li>
      </ul>
    </div>

    <footer class="page-foot">
      <span>共 {{ installs.length }} 个安装期，{{ unattached.length }} 条采样仍待核</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import { request } from '@/api/client'

type Install = {
  install_code: string
  sensor_no: string
  install_seq: number
  install_position: string
  install_start: string | null
  install_end: string | null
  status: string
  binding_status: string
  confirmation_no: string | null
  sample_count: number
  pending_review: number
}

type Sample = {
  sample_no: string
  sample_date: string
  legacy_sensor_no: string
  binding_status: string
}

type Receipt = {
  receipt_no: string
  verification_ref: string | null
  action: string
  install_code: string
}

type InstallView = Install & {
  samples: Array<{ sample_no: string; sample_date: string; binding_status: string }>
  legacy_confirmation: { confirmation_no: string; origin: string } | null
  sync_attempts: Array<{ outcome: string; message: string }>
  receipts: Receipt[]
}

const state = ref<'loading' | 'ready' | 'error'>('loading')
const errorMessage = ref('')
const busy = ref(false)
const installs = ref<Install[]>([])
const unattached = ref<Sample[]>([])
const legacyView = ref<InstallView | null>(null)
const confirmReceipt = ref<{ confirmation_no: string; message: string } | null>(null)
const displacementReceipt = ref<Receipt | null>(null)
const extraReceipts = ref<Array<Receipt & { kind: string; key: string }>>([])

const legacy = ref({ install_code: 'INS-SENS-003-01', sample_no: 'STRA-H-006', operator: '校验员甲', client_req_no: '' })
const confirm = ref({ install_code: 'INS-SENS-003-02', operator: '部署责任人乙', client_req_no: '' })
const displacement = ref({ record_no: 'DISP-003', operator: '校验员甲', client_req_no: '' })

const closedInstalls = computed(() => installs.value.filter((item) => item.install_end))
const openInstalls = computed(() => installs.value.filter((item) => !item.install_end))
const legacySamples = computed(() => legacyView.value?.samples ?? [])

const receipts = computed(() => {
  const rows: Array<Receipt & { kind: string; key: string }> = [...extraReceipts.value]
  for (const item of legacyView.value?.receipts ?? []) {
    rows.push({ ...item, kind: '历史应变', key: item.receipt_no })
  }
  if (displacementReceipt.value) {
    rows.push({ ...displacementReceipt.value, kind: '本轮位移', key: displacementReceipt.value.receipt_no })
  }
  return rows
})

async function loadList() {
  const response = await request('/api/installs')
  if (!response.ok) throw new Error('安装期视图读取失败')
  const payload = await response.json()
  installs.value = payload.items
  const loose = await request('/api/installs/unattached')
  if (!loose.ok) throw new Error('待核采样读取失败')
  unattached.value = (await loose.json()).items
}

async function loadLegacyView() {
  if (!legacy.value.install_code) return
  const response = await request(`/api/installs/${encodeURIComponent(legacy.value.install_code)}`)
  if (!response.ok) throw new Error('安装期视图读取失败')
  legacyView.value = await response.json()
  if (!legacyView.value?.samples.some((item) => item.sample_no === legacy.value.sample_no)) {
    legacy.value.sample_no = legacyView.value?.samples[0]?.sample_no ?? ''
  }
}

async function loadAll() {
  state.value = 'loading'
  errorMessage.value = ''
  try {
    await loadList()
    await loadLegacyView()
    state.value = 'ready'
  } catch (error) {
    state.value = 'error'
    errorMessage.value = error instanceof Error ? error.message : '安装期视图读取失败'
  }
}

watch(() => legacy.value.install_code, loadLegacyView)

function nextRequest(prefix: string) {
  return `${prefix}-${Date.now()}-${Math.floor(Math.random() * 1000)}`
}

async function submitLegacy() {
  busy.value = true
  errorMessage.value = ''
  try {
    legacy.value.client_req_no ||= nextRequest('LEG')
    const response = await request(
      `/api/installs/${encodeURIComponent(legacy.value.install_code)}/legacy-strain`,
      { method: 'POST', body: JSON.stringify(legacy.value) },
    )
    const result = await response.json()
    if (!result.ok) throw new Error(result.message)
    await loadAll()
    extraReceipts.value = [{ ...result.receipt, kind: '历史应变', key: result.receipt.receipt_no }]
    legacy.value.client_req_no = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '历史应变办理失败'
  } finally {
    busy.value = false
  }
}

async function submitConfirm() {
  busy.value = true
  errorMessage.value = ''
  try {
    confirm.value.client_req_no ||= nextRequest('NEW')
    const response = await request(
      `/api/installs/${encodeURIComponent(confirm.value.install_code)}/confirm`,
      { method: 'POST', body: JSON.stringify(confirm.value) },
    )
    const result = await response.json()
    if (!result.ok) throw new Error(result.message)
    confirmReceipt.value = { confirmation_no: result.confirmation_no, message: result.message }
    await loadAll()
    confirm.value.client_req_no = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '安装确认失败'
  } finally {
    busy.value = false
  }
}

async function submitDisplacement() {
  busy.value = true
  errorMessage.value = ''
  try {
    displacement.value.client_req_no ||= nextRequest('DISP')
    const response = await request(
      `/api/installs/${encodeURIComponent(confirm.value.install_code)}/displacement`,
      { method: 'POST', body: JSON.stringify(displacement.value) },
    )
    const result = await response.json()
    if (!result.ok) throw new Error(result.message)
    displacementReceipt.value = result.receipt
    await loadAll()
    displacement.value.client_req_no = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '位移读数办理失败'
  } finally {
    busy.value = false
  }
}

onMounted(loadAll)
</script>

<style scoped>
.migration-note {
  background: #eef4ea;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  font-size: 13px;
  line-height: 1.7;
  margin-bottom: 14px;
}
.tag {
  display: inline-block;
  background: #175849;
  color: #fff;
  border-radius: 4px;
  padding: 1px 8px;
  font-size: 12px;
  margin-right: 8px;
}
.pending-box {
  background: #fff7e6;
  border: 1px solid #f0d48a;
  border-radius: 10px;
  padding: 12px 16px;
  margin-top: 14px;
}
.pending-box h4 {
  margin: 0 0 6px;
}
.pending-box ul {
  margin: 6px 0 0;
  padding-left: 18px;
  font-size: 13px;
}
.work-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 14px;
  margin-top: 16px;
}
.work-card {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
}
.work-card h3 {
  margin: 0 0 6px;
}
.work-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 10px 0;
  padding: 12px;
  background: #f7faf5;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.work-form label span {
  display: block;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 4px;
}
.work-form input,
.work-form select {
  width: 100%;
  font: inherit;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 7px;
  background: #fff;
}
.detail-box {
  background: #f4f8f1;
  border-left: 4px solid #175849;
  border-radius: 6px;
  padding: 10px 12px;
  font-size: 13px;
  line-height: 1.7;
}
.sync-warn {
  display: block;
  color: #a15c00;
  font-size: 12px;
}
.receipt-line {
  font-size: 13px;
  background: #eff6ff;
  border-radius: 6px;
  padding: 8px 10px;
}
.result-panel {
  margin-top: 16px;
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
}
.result-panel h4 {
  margin: 0 0 8px;
}
.result-panel ul {
  list-style: none;
  margin: 0;
  padding: 0;
  font-size: 13px;
}
.result-panel li {
  padding: 5px 0;
  border-bottom: 1px solid #f0f2f5;
}
code {
  font-family: "IBM Plex Mono", monospace;
  background: #eef1ee;
  border-radius: 4px;
  padding: 1px 6px;
}
</style>
