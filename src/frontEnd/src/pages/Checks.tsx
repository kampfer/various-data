import React, { useState } from 'react';
import {
    Alert,
    Button,
    Card,
    Col,
    Descriptions,
    Empty,
    Row,
    Space,
    Statistic,
    Table,
    Tag,
    Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import dayjs from 'dayjs';

import { errorMessage, fetchCheckers, runCheck } from '../api';
import { CHECK_LEVEL_COLORS, CHECK_LEVEL_LABELS } from '../constants';
import { usePolling } from '../hooks/usePolling';
import type { CheckItem, CheckLevel, CheckReport } from '../types';

const SCOPE_LABELS: Record<string, string> = {
    table: '数据表',
    rows: '记录数',
    latest_sina_id: '最新快讯标识',
    earliest_create_time: '最早入库时间',
    latest_create_time: '最新入库时间',
    window_days: '语义检查窗口(天)',
};

function renderNumber(value: number | null): React.ReactNode {
    return value === null || value === undefined ? '-' : value;
}

const columns: ColumnsType<CheckItem> = [
    {
        title: '结果',
        dataIndex: 'passed',
        width: 80,
        render: (passed: boolean, record) =>
            passed ? (
                <Tag color="green">通过</Tag>
            ) : (
                <Tag color={CHECK_LEVEL_COLORS[record.level]}>异常</Tag>
            ),
    },
    { title: '编号', dataIndex: 'code', width: 70 },
    {
        title: '级别',
        dataIndex: 'level',
        width: 80,
        render: (level: CheckLevel) => (
            <Tag color={CHECK_LEVEL_COLORS[level]}>{CHECK_LEVEL_LABELS[level]}</Tag>
        ),
    },
    { title: '检查项', dataIndex: 'title', width: 180 },
    { title: '描述', dataIndex: 'description', width: 300 },
    { title: '指标', dataIndex: 'metric', width: 190 },
    { title: '实测值', dataIndex: 'value', width: 100, render: renderNumber },
    { title: '阈值', dataIndex: 'threshold', width: 100, render: renderNumber },
    { title: '详情', dataIndex: 'detail' },
];

function ReportView({ report }: { report: CheckReport }) {
    if (report.status === 'failed') {
        return (
            <Card title="检查结果">
                <Alert
                    type="error"
                    showIcon
                    message="检查未完成"
                    description={report.error ?? '未知原因'}
                />
            </Card>
        );
    }

    const passed = report.items.filter((item) => item.passed).length;
    const rows = [...report.items].sort(
        (left, right) => Number(left.passed) - Number(right.passed)
    );

    return (
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Card title="检查概览">
                <Row gutter={16}>
                    <Col span={6}>
                        <Statistic
                            title="异常（错误）"
                            value={report.summary.error}
                            valueStyle={{ color: '#cf1322' }}
                        />
                    </Col>
                    <Col span={6}>
                        <Statistic
                            title="异常（警告）"
                            value={report.summary.warning}
                            valueStyle={{ color: '#d46b08' }}
                        />
                    </Col>
                    <Col span={6}>
                        <Statistic title="通过" value={passed} />
                    </Col>
                    <Col span={6}>
                        <Statistic title="耗时(毫秒)" value={report.duration_ms} />
                    </Col>
                </Row>
                <Descriptions column={2} size="small" style={{ marginTop: 16 }}>
                    <Descriptions.Item label="检查时间">
                        {dayjs(report.checked_at).format('YYYY-MM-DD HH:mm:ss')}
                    </Descriptions.Item>
                    {Object.entries(report.scope).map(([key, value]) => (
                        <Descriptions.Item key={key} label={SCOPE_LABELS[key] ?? key}>
                            {value === null ? '-' : String(value)}
                        </Descriptions.Item>
                    ))}
                </Descriptions>
            </Card>
            <Card title={`检查项（${report.items.length}）`}>
                {passed === report.items.length && (
                    <Alert
                        type="success"
                        showIcon
                        message="全部检查项通过"
                        style={{ marginBottom: 16 }}
                    />
                )}
                <Table
                    columns={columns}
                    dataSource={rows}
                    rowKey={(record) => `${record.code}-${record.metric}`}
                    pagination={false}
                    size="small"
                    scroll={{ x: 1500 }}
                />
            </Card>
        </Space>
    );
}

export default function ChecksPage() {
    const { data: checkers, loading, error: loadError } = usePolling(fetchCheckers, null);
    const [report, setReport] = useState<CheckReport | null>(null);
    const [running, setRunning] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);

    const start = async (checkerId: string) => {
        setRunning(checkerId);
        setError(null);
        try {
            setReport(await runCheck(checkerId));
        } catch (err) {
            setReport(null);
            setError(errorMessage(err));
        } finally {
            setRunning(null);
        }
    };

    if (loadError) {
        return <Alert type="error" showIcon message="加载检查器失败" description={loadError} />;
    }
    if (!checkers || (loading && checkers.length === 0)) {
        return <Card loading />;
    }

    return (
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
            {error && (
                <Alert type="error" showIcon message="检查请求失败" description={error} />
            )}
            {checkers.map((checker) => (
                <Card
                    key={checker.id}
                    title={checker.name}
                    extra={
                        <Button
                            type="primary"
                            loading={running === checker.id}
                            disabled={running !== null && running !== checker.id}
                            onClick={() => void start(checker.id)}
                        >
                            {running === checker.id ? '检查中' : '开始检查'}
                        </Button>
                    }
                >
                    <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
                        {checker.description}
                    </Typography.Paragraph>
                </Card>
            ))}
            {report ? <ReportView report={report} /> : <Empty description="尚未执行检查" />}
        </Space>
    );
}
