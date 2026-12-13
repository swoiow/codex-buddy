export const en = {
  stores: {
    operator: {
      modelNotInCatalog:
        "Selected model is no longer in the runtime catalog. Refresh the selection.",
      errorRefreshInspect: "{message} Refresh and inspect the current state.",
      deliveryUnconfirmed:
        "Delivery was not confirmed. Inspect the refreshed ledger before any new command.",
      deliveryUnconfirmedWithReference:
        "{reference}: Delivery was not confirmed. Inspect the refreshed ledger before any new command.",
      reconcileConfirm:
        "Have you inspected the ledger and runtime? This only clears the UI warning; it does not retry or resolve a server job.",
      unsupportedCapabilityContract: "Unsupported capability contract",
      invalidProfileRevision: "Invalid profile revision",
      invalidPlanRevision: "Invalid plan revision",
      invalidReport: "Invalid report",
      invalidModelCatalog: "Invalid model catalog",
      invalidConversationIdentity: "Invalid conversation identity",
      invalidEvidenceIdentity: "Invalid evidence identity",
      invalidFactEvidence: "Invalid fact evidence",
    },
    conversations: {
      repeatedHistoryCursor: "Repeated history cursor",
    },
    observer: {
      invalidEventResponse: "Invalid event response; stream stopped.",
      observerTokenRejected: "Observer token or policy rejected.",
      connectionUnavailable: "Connection unavailable. Check backend and Origin, then reconnect.",
      retrying: "Retry {attempt} of {total}",
      invalidEventBatch: "Invalid event batch",
    },
    drafts: {},
  },
};

export const zhCN: typeof en = {
  stores: {
    operator: {
      modelNotInCatalog: "所选模型已不在运行时目录中。请刷新选择。",
      errorRefreshInspect: "{message}请刷新并检查当前状态。",
      deliveryUnconfirmed: "投递未得到确认。在发送任何新命令之前，请先检查刷新后的账本。",
      deliveryUnconfirmedWithReference:
        "{reference}：投递未得到确认。在发送任何新命令之前，请先检查刷新后的账本。",
      reconcileConfirm:
        "你是否已检查账本和运行时？这只会清除界面警告；不会重试或解决服务器上的任务。",
      unsupportedCapabilityContract: "不支持的能力契约",
      invalidProfileRevision: "配置档案版本无效",
      invalidPlanRevision: "计划版本无效",
      invalidReport: "报告无效",
      invalidModelCatalog: "模型目录无效",
      invalidConversationIdentity: "会话标识无效",
      invalidEvidenceIdentity: "证据标识无效",
      invalidFactEvidence: "事实证据无效",
    },
    conversations: {
      repeatedHistoryCursor: "历史记录游标重复",
    },
    observer: {
      invalidEventResponse: "事件响应无效；流已停止。",
      observerTokenRejected: "观察者令牌或策略被拒绝。",
      connectionUnavailable: "连接不可用。请检查后端和 Origin，然后重新连接。",
      retrying: "第 {attempt} 次重试，共 {total} 次",
      invalidEventBatch: "事件批次无效",
    },
    drafts: {},
  },
};
