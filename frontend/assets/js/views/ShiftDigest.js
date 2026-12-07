(function () {
  window.ShiftDigest = {
    data() {
      return { board: null, cuts: [], err: "" };
    },
    methods: {
      async load() {
        try {
          const [b, p] = await Promise.all([YarnApi.shiftBoard(), YarnApi.pendingCuts()]);
          this.board = b;
          this.cuts = p.items || [];
        } catch (e) {
          this.err = e.message;
        }
      },
    },
    mounted() {
      this.load();
    },
    template:
      '<div class="panel">' +
      '<div class="panel-head">班次摘要与裁切口</div>' +
      '<p class="err" v-if="err" style="padding:0 16px">{{ err }}</p>' +
      '<div class="detail-grid" v-if="board">' +
      '<div><h3>在制概况</h3>' +
      '<div class="kv" v-for="(cnt, st) in board.digest.by_status" :key="st">' +
      '<span class="k">{{ st }}</span><span>{{ cnt }} 批</span></div>' +
      '<p>含水偏高 {{ board.digest.moist_high }} 批 · 色牢待回 {{ board.digest.colorfast_wait }} 批</p></div>' +
      '<div><h3>染缸看板</h3>' +
      '<div class="table-wrap" style="padding:0">' +
      '<table class="data"><thead><tr><th>染缸</th><th>阀位灯</th><th>在染灯</th><th>看板状态</th></tr></thead>' +
      '<tbody><tr v-for="v in board.vats" :key="v.vat_code" ' +
      ':class="{ \'row-valve-down\': !v.valve_feedback_ok }">' +
      '<td>{{ v.vat_code }}</td>' +
      '<td><span :class="v.valve_feedback_ok ? \'badge badge-ok\' : \'badge badge-warn\'">' +
      '{{ v.valve_feedback_ok ? "正常" : "中断" }}</span></td>' +
      '<td><span class="dyeing-light" :class="{ on: v.dyeing_light }"></span>' +
      '{{ v.dyeing_light ? "在染" : "未在染" }}</td>' +
      '<td><strong v-if="v.board_status === \'阀断待修\'" class="err">{{ v.board_status }}</strong>' +
      '<span v-else>{{ v.board_status }}</span></td>' +
      '</tr></tbody></table></div></div>' +
      '<div><h3>待实现裁切（{{ cuts.length }}）</h3>' +
      '<ul style="font-size:0.85rem;max-height:360px;overflow:auto;padding-left:18px">' +
      '<li v-for="c in cuts" :key="c.id">{{ c.label }}</li></ul></div></div></div>',
  };
})();
