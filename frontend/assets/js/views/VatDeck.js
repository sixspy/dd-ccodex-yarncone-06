(function () {
  function pad(n) {
    return String(n).padStart(2, "0");
  }

  // 秒表只渲染服务端正式计时账 elapsed_seconds，本地不自由累加、不挂本地跳字定时器
  function formatStopwatch(seconds) {
    const s = Number(seconds) || 0;
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    return pad(h) + ":" + pad(m) + ":" + pad(r);
  }

  window.VatDeck = {
    data() {
      return { vats: [], lots: [], lotPick: null, err: "", msg: "" };
    },
    methods: {
      fmt(seconds) {
        return formatStopwatch(seconds);
      },
      async load() {
        this.err = "";
        try {
          const [v, c] = await Promise.all([YarnApi.listVats(), YarnApi.listCones()]);
          this.vats = v.items || [];
          this.lots = c.items || [];
        } catch (e) {
          this.err = e.message;
        }
      },
      async start(vat) {
        if (!this.lotPick) {
          this.err = "请选择纱批";
          return;
        }
        // 阀位灯不亮：前端先拦一道，秒表不许走（服务端同事务硬闸兜底）
        if (!vat.valve_feedback_ok) {
          this.err = "染缸阀反馈断禁开染程计时";
          return;
        }
        this.err = "";
        this.msg = "";
        try {
          await YarnApi.startVat(vat.vat_code, this.lotPick);
          this.msg = "已开染程 " + vat.vat_code;
          await this.load();
        } catch (e) {
          this.err = e.message;
        }
      },
      async close(vat) {
        if (!vat.occupied_lot_id) return;
        try {
          await YarnApi.closeVat(vat.vat_code, vat.occupied_lot_id);
          this.msg = "已结案 " + vat.vat_code;
          await this.load();
        } catch (e) {
          this.err = e.message;
        }
      },
    },
    mounted() {
      this.load();
    },
    template: `
      <div class="panel">
        <div class="panel-head">染缸控制台</div>
        <div style="padding:12px 16px;display:flex;gap:12px;align-items:center;flex-wrap:wrap">
          <label>挂批纱批 ID</label>
          <select v-model="lotPick" style="padding:8px;border-radius:8px">
            <option :value="null">—</option>
            <option v-for="l in lots" :key="l.id" :value="l.id">{{ l.lot_code }} ({{ l.id }})</option>
          </select>
          <span class="err" v-if="err">{{ err }}</span>
          <span style="color:var(--ok)" v-if="msg">{{ msg }}</span>
        </div>
        <div class="vat-grid">
          <div v-for="v in vats" :key="v.vat_code" class="vat-tile"
               :class="{ occupied: v.occupied_lot_id, 'valve-down': !v.valve_feedback_ok }">
            <strong>{{ v.vat_code }}</strong>
            <div>容量 {{ v.capacity_kg }} kg</div>
            <div>
              阀位灯
              <span :class="v.valve_feedback_ok ? 'badge badge-ok' : 'badge badge-warn'">
                {{ v.valve_feedback_ok ? '正常' : '中断' }}
              </span>
            </div>
            <div v-if="v.occupied_lot">占用 {{ v.occupied_lot.lot_code }}</div>
            <div class="stopwatch" :class="{ frozen: !v.timer_running }">
              染程秒表 <span class="stopwatch-digits">{{ fmt(v.elapsed_seconds) }}</span>
              <span class="lot-meta">{{ v.timer_running ? '正式计时中' : '停表（未开计）' }}</span>
            </div>
            <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap">
              <button class="btn btn-primary" @click="start(v)"
                      :disabled="!v.valve_feedback_ok"
                      :title="v.valve_feedback_ok ? '开染程' : '阀断待修，升温段保持灰色'">
                开染程
              </button>
              <button class="btn" :disabled="!v.heatup_enabled"
                      :class="{ 'btn-grey': !v.heatup_enabled }">
                升温段
              </button>
              <button class="btn" style="background:var(--cream-200)" @click="close(v)" v-if="v.occupied_lot_id">结案</button>
            </div>
            <div class="repair-tag" v-if="!v.valve_feedback_ok">检修牌：阀断待修，秒表保持停住</div>
          </div>
        </div>
      </div>
    `,
  };
})();
