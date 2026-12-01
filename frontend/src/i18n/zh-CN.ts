/** 简体中文词典 */
export const ZH = {
  app: {
    title: "三智能体协作台",
    subtitle: "Claude · Codex · Antigravity",
  },

  toolbar: {
    newRun: "新建任务",
    run: "运行",
    pause: "暂停",
    resume: "继续",
    stop: "停止",
    commandPalette: "命令面板",
    search: "搜索",
    toggleSidebar: "显示/隐藏侧栏",
    toggleInspector: "显示/隐藏检查器",
    toggleLogs: "显示/隐藏日志",
    settings: "设置",
  },

  view: {
    label: "视图",
    lr: "左右视图",
    tb: "上下视图",
  },

  theme: {
    label: "主题",
    light: "浅色",
    dark: "深色",
    system: "跟随系统",
    toggle: "切换主题",
  },

  timeline: {
    pendingApproval: "待审批",
    running: "运行中",
    history: "历史",
    templates: "模板库",
  },

  nodeType: {
    plan: "规划",
    research: "调研",
    implement: "实现",
    review: "审查",
    test: "测试",
    decide: "决策",
    approve: "审批",
    merge: "合入",
    rollback: "回退",
    memory: "记忆",
    retrieve: "检索",
    summary: "总结",
    custom: "自定义",
  },

  agent: {
    claude: "Claude",
    codex: "Codex",
    agy: "Antigravity",
    jev: "JEV 决策",
    tokenplan: "Token Plan",
    system: "系统",
  },

  status: {
    idle: "空闲",
    queued: "排队中",
    running: "运行中",
    waiting: "等待中",
    pendingApproval: "待审批",
    success: "成功",
    failed: "失败",
    error: "错误",
    cancelled: "已取消",
    skipped: "已跳过",
    merged: "已合入",
    rolledBack: "已回退",
  },

  model: {
    label: "模型",
    auto: "自动",
    fast: "快速",
    balanced: "均衡",
    strongest: "最强",
  },

  effort: {
    label: "推理强度",
    low: "低",
    medium: "中",
    high: "高",
    xhigh: "超高",
    max: "极限",
  },

  mode: {
    readonly: "只读",
    worktree: "隔离工作树",
  },

  inspector: {
    tabs: {
      prompt: "提示词与模型",
      decision: "决策与验收",
      artifacts: "产物与 Diff",
      memory: "记忆与检索",
    },
    promptLabel: "提示词",
    systemPrompt: "系统提示词",
    modelLabel: "模型",
    effortLabel: "推理强度",
    decisionReason: "决策理由",
    probabilities: "路由概率",
    acceptance: "验收标准",
    artifactList: "产物列表",
    diff: "变更对比",
    additions: "新增",
    deletions: "删除",
    memoryHits: "命中记忆",
    retrievalQuery: "检索查询",
    tokens: "Token 用量",
    duration: "耗时",
    cost: "费用",
  },

  actions: {
    saveSnapshot: "存档快照",
    revertToArtifact: "回退到此产物",
    approveMerge: "批准合入",
    revertMerge: "回退合入",
    extendNextStage: "延伸下一阶段",
    saveAsTemplate: "另存为模板",
    exportRetro: "导出复盘",
    cancel: "取消",
    confirm: "确认",
    copy: "复制",
    copied: "已复制",
    retry: "重试",
    close: "关闭",
  },

  logs: {
    title: "日志",
    clear: "清空",
    follow: "跟随最新",
    filter: "筛选日志",
  },

  empty: {
    canvas: "还没有任务。按 ⌘K 打开命令面板，或点击「新建任务」开始。",
    canvasTitle: "开始一次协作",
    pendingApproval: "暂无待审批事项",
    running: "当前没有运行中的任务",
    history: "暂无历史记录",
    templates: "模板库为空，可将任意任务「另存为模板」",
    inspector: "选择一个节点以查看详情",
    artifacts: "此阶段尚无产物",
    diff: "没有文件变更",
    memory: "未命中任何记忆",
    logs: "暂无日志输出",
    search: "没有匹配的结果",
  },

  confirm: {
    approveMerge: "确定将此工作树的变更合入主分支吗？",
    revertMerge: "确定回退本次合入吗？此操作会创建一个回退提交。",
    revertToArtifact: "确定回退到此产物吗？之后的阶段将被标记为已回退。",
  },

  a11y: {
    activeNode: "正在运行的节点",
    milestone: "里程碑产物",
    scopeBand: "影响范围标尺",
  },
} as const;

export type ZhDict = typeof ZH;
export default ZH;
