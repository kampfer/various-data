import type { CheckLevel, RunStatus, TriggerKind } from './types';

export const STATUS_LABELS: Record<RunStatus, string> = {
    pending: '待执行',
    running: '运行中',
    success: '成功',
    failed: '失败',
    lost: '丢失',
    interrupted: '已中断',
    cancelled: '已取消',
};

export const STATUS_COLORS: Record<RunStatus, string> = {
    pending: 'blue',
    running: 'processing',
    success: 'green',
    failed: 'red',
    lost: 'magenta',
    interrupted: 'orange',
    cancelled: 'default',
};

export const TRIGGER_LABELS: Record<TriggerKind, string> = {
    schedule: '计划',
    catchup: '补跑',
    manual: '手动',
    retry: '重试',
};

export const CHECK_LEVEL_LABELS: Record<CheckLevel, string> = {
    error: '错误',
    warning: '警告',
    info: '信息',
};

export const CHECK_LEVEL_COLORS: Record<CheckLevel, string> = {
    error: 'red',
    warning: 'orange',
    info: 'blue',
};
