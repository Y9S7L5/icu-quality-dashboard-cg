<template>
  <div class="guide">
    <aside class="guide-nav">
      <button
        v-for="item in guides"
        :key="item.code"
        :class="{ active: item.code === activeCode }"
        @click="activeCode = item.code"
      >
        <span>{{ item.displayCode || displayCode(item.code) }}</span>
        <strong>{{ item.title }}</strong>
      </button>
    </aside>

    <section class="guide-body" v-if="active">
      <div class="hero">
        <span class="code">{{ active.displayCode || displayCode(active.code) }}</span>
        <div>
          <h2>{{ active.title }}</h2>
          <p>{{ active.source }}</p>
        </div>
      </div>

      <div class="formula-card">
        <template v-if="active.formula">
          <div class="formula-text">{{ active.formula }}</div>
        </template>
        <template v-else>
          <div class="fraction">
            <div>{{ active.numerator }}</div>
            <span></span>
            <div>{{ active.denominator }}</div>
          </div>
          <strong>{{ multiplierText(active.code) }}</strong>
        </template>
      </div>

      <div class="info-grid">
        <article>
          <label>分子口径</label>
          <p>{{ active.numerator }}</p>
        </article>
        <article>
          <label>分母口径</label>
          <p>{{ active.denominator }}</p>
        </article>
        <article class="wide">
          <label>计算规则</label>
          <p>{{ active.rule }}</p>
        </article>
        <article>
          <label>保留 / 纳入</label>
          <p>{{ active.include }}</p>
        </article>
        <article>
          <label>排除 / 去重</label>
          <p>{{ active.exclude }}</p>
        </article>
        <article>
          <label>去重口径</label>
          <p>{{ active.dedupe }}</p>
        </article>
        <article>
          <label>人工核查重点</label>
          <p>{{ active.audit }}</p>
        </article>
      </div>

      <div v-if="active.branches?.length" class="detail-section">
        <h3>分支判定口径</h3>
        <div class="branch-grid">
          <div v-for="b in active.branches" :key="b.name" class="branch-card">
            <strong>{{ b.name }}</strong>
            <p>{{ b.rule }}</p>
          </div>
        </div>
      </div>

      <div v-if="active.icdList?.length" class="detail-section">
        <h3>ICD 编码清单</h3>
        <div class="icd-groups">
          <div v-for="g in active.icdList" :key="g.group" class="icd-group">
            <strong>{{ g.group }}</strong>
            <div class="icd-rows">
              <div v-for="item in g.items" :key="item[0]" class="icd-row">
                <code>{{ item[0] }}</code>
                <span>{{ item[1] }}</span>
              </div>
            </div>
          </div>
        </div>
        <p v-if="active.icdNote" class="icd-note">{{ active.icdNote }}</p>
      </div>

      <div v-if="active.steps?.length" class="detail-section">
        <h3>系统判定步骤</h3>
        <ol>
          <li v-for="s in active.steps" :key="s">{{ s }}</li>
        </ol>
      </div>

      <div v-if="active.exclusions?.length" class="detail-section">
        <h3>明确排除情形</h3>
        <ul>
          <li v-for="e in active.exclusions" :key="e">{{ e }}</li>
        </ul>
      </div>

      <div class="note">
        系统来源：{{ active.systemSource }}
      </div>
    </section>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue';
import { INDICATORS } from '../config/indicators.js';
import { getIndicatorGuide } from '../config/indicatorGuide.js';

const guides = getIndicatorGuide();
const activeCode = ref(guides[0]?.code || '');
const active = computed(() => guides.find(i => i.code === activeCode.value));

function displayCode(code) {
  return INDICATORS.find(i => i.code === code)?.displayCode || code;
}
function multiplierText(code) {
  const ind = INDICATORS.find(i => i.code === code);
  if (!ind) return '';
  if (ind.type === 'permille') return 'x 1000';
  if (ind.type === 'proportion' || ind.type === 'index') return '';
  return 'x 100%';
}
</script>

<style scoped>
.guide { display:grid; grid-template-columns:260px minmax(0,1fr); gap:18px; min-height:560px; }
.guide-nav { border-right:1px solid var(--border); padding-right:12px; overflow:auto; max-height:68vh; }
.guide-nav button { width:100%; display:flex; gap:8px; align-items:center; text-align:left;
  background:var(--bg-surface); border:1px solid transparent; border-radius:var(--radius-sm); padding:9px 10px; cursor:pointer;
  color:var(--text-body); margin-bottom:5px; }
.guide-nav button:hover { background:var(--brand-weak); border-color:rgba(30,94,184,0.2); }
.guide-nav button.active { background:var(--brand-weak); border-color:var(--brand); color:var(--brand); }
.guide-nav span { flex-shrink:0; width:54px; font-size:var(--fs-caption); font-weight:800; color:var(--brand); }
.guide-nav strong { min-width:0; font-size:var(--fs-label); font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.guide-body { overflow:auto; max-height:68vh; padding-right:4px; }
.hero { display:flex; gap:14px; align-items:flex-start; background:var(--brand-weak);
  border:1px solid rgba(30,94,184,0.15); border-radius:var(--radius-card); padding:16px; margin-bottom:14px; }
.code { flex-shrink:0; background:var(--brand); color:#fff; border-radius:var(--radius-sm); padding:7px 10px;
  font-size:var(--fs-label); font-weight:800; }
h2 { margin:0 0 6px; font-size:var(--fs-h1); color:var(--text-title); letter-spacing:0; }
.hero p { margin:0; color:var(--text-sub); font-size:var(--fs-label); line-height:1.7; }
.formula-card { display:flex; align-items:center; justify-content:center; gap:18px; background:var(--bg-surface);
  border:1px solid var(--border); border-radius:var(--radius-card); padding:18px; margin-bottom:14px; }
.fraction { min-width:min(460px,100%); text-align:center; color:var(--text-title); font-size:var(--fs-body); line-height:1.6; }
.formula-text { font-size:var(--fs-h2); color:var(--text-title); font-weight:600; text-align:center; padding:6px 0; }
.fraction span { display:block; height:1px; background:var(--border-strong); margin:7px 0; }
.formula-card strong { color:var(--brand); font-size:18px; }
.info-grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; }
article { background:var(--bg-surface); border:1px solid var(--border); border-radius:var(--radius-card); padding:13px 14px; }
article.wide { grid-column:1 / -1; }
label { display:block; color:var(--brand); font-size:var(--fs-caption); font-weight:800; margin-bottom:7px; }
article p { margin:0; color:var(--text-body); font-size:var(--fs-label); line-height:1.75; }
.detail-section { margin-top:14px; background:var(--bg-surface); border:1px solid var(--border); border-radius:var(--radius-card); padding:14px 16px; }
.detail-section h3 { margin:0 0 10px; color:var(--brand); font-size:var(--fs-body); }
.branch-grid { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
.branch-card { background:var(--bg-subtle); border:1px solid var(--border); border-radius:var(--radius-sm); padding:11px 12px; }
.branch-card strong { display:block; color:var(--text-title); font-size:var(--fs-label); margin-bottom:5px; }
.branch-card p { margin:0; color:var(--text-sub); font-size:var(--fs-label); line-height:1.65; }
.icd-groups { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
.icd-group { background:var(--bg-subtle); border:1px solid var(--border); border-radius:var(--radius-sm); padding:11px 12px; }
.icd-group > strong { display:block; color:var(--text-title); font-size:var(--fs-label); margin-bottom:7px; }
.icd-rows { display:grid; gap:4px; }
.icd-row { display:flex; gap:10px; align-items:baseline; }
.icd-row code { flex-shrink:0; min-width:74px; font-family:ui-monospace, Consolas, monospace; font-size:var(--fs-caption);
  font-weight:700; color:var(--brand); background:var(--brand-weak); border:1px solid rgba(30,94,184,0.18);
  border-radius:4px; padding:1px 6px; text-align:center; }
.icd-row span { color:var(--text-sub); font-size:var(--fs-label); line-height:1.6; }
.icd-note { margin:10px 0 0; color:var(--text-faint); font-size:var(--fs-caption); line-height:1.7; }
ol, ul { margin:0; padding-left:20px; color:var(--text-body); font-size:var(--fs-label); line-height:1.8; }
li + li { margin-top:4px; }
.note { margin-top:12px; color:var(--text-faint); font-size:var(--fs-caption); line-height:1.7; background:var(--bg-subtle);
  border:1px dashed var(--border-strong); border-radius:var(--radius-card); padding:12px 14px; }
@media (max-width: 900px) {
  .guide { grid-template-columns:1fr; }
  .guide-nav { border-right:0; border-bottom:1px solid var(--border); padding-right:0; padding-bottom:10px; max-height:220px; }
  .info-grid { grid-template-columns:1fr; }
  .branch-grid { grid-template-columns:1fr; }
  .icd-groups { grid-template-columns:1fr; }
}
</style>
