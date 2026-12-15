import React, { useState } from 'react';
import { Alert, Button, Card, Input, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';

import { errorMessage, runSql } from '../api';
import type { SqlCell, SqlQueryResult } from '../types';

const { TextArea } = Input;

type RowData = Record<string, SqlCell>;

export default function SqlConsolePage() {
    const [sql, setSql] = useState('');
    const [result, setResult] = useState<SqlQueryResult | null>(null);
    const [running, setRunning] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const execute = async () => {
        const statement = sql.trim();
        if (!statement) {
            return;
        }
        setRunning(true);
        setError(null);
        try {
            setResult(await runSql(statement));
        } catch (err) {
            setResult(null);
            setError(errorMessage(err));
        } finally {
            setRunning(false);
        }
    };

    const columns: ColumnsType<RowData> = (result?.columns ?? []).map((name, index) => ({
        title: name,
        dataIndex: String(index),
        key: String(index),
        ellipsis: true,
        render: (value: SqlCell) =>
            value === null ? (
                <Typography.Text type="secondary">NULL</Typography.Text>
            ) : (
                String(value)
            ),
    }));

    const dataSource: RowData[] = (result?.rows ?? []).map((row, rowIndex) => {
        const record: RowData = { key: String(rowIndex) };
        row.forEach((cell, index) => {
            record[String(index)] = cell;
        });
        return record;
    });

    return (
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Card
                title="SQL 查询"
                extra={
                    <Button
                        type="primary"
                        loading={running}
                        disabled={!sql.trim()}
                        onClick={() => void execute()}
                    >
                        {running ? '执行中' : '执行'}
                    </Button>
                }
            >
                <TextArea
                    value={sql}
                    onChange={(event) => setSql(event.target.value)}
                    rows={8}
                    placeholder="SELECT * FROM sf_news LIMIT 10"
                    style={{ fontFamily: 'Consolas, monospace' }}
                />
                <Typography.Paragraph type="secondary" style={{ marginTop: 8, marginBottom: 0 }}>
                    仅支持单条 SELECT / WITH / EXPLAIN；超时 5 秒，最多返回 500 行。
                </Typography.Paragraph>
            </Card>
            {error && (
                <Alert type="error" showIcon message="查询请求失败" description={error} />
            )}
            {result?.error && (
                <Alert type="error" showIcon message="查询失败" description={result.error} />
            )}
            {result && !result.error && (
                <Card
                    title="查询结果"
                    extra={
                        <Space>
                            {result.truncated && <Tag color="orange">已截断</Tag>}
                            <Typography.Text type="secondary">
                                返回 {result.row_count} 行 · 耗时 {result.duration_ms} ms
                            </Typography.Text>
                        </Space>
                    }
                >
                    <Table
                        columns={columns}
                        dataSource={dataSource}
                        rowKey="key"
                        pagination={false}
                        size="small"
                        scroll={{ x: 'max-content' }}
                    />
                </Card>
            )}
        </Space>
    );
}
