import asyncio
from typing import Type, Dict, Any, Union, List
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from loguru import logger

class SQLExecutionInput(BaseModel):
    sql: str = Field(description="The ClickHouse SQL query to execute. Must be a valid read-only SELECT statement.")

class SQLSafeExecutionSkill(BaseTool):
    name: str = "execute_audit_sql"
    description: str = (
        "医保审计物理探针：在 ClickHouse 数据库上执行只读 SELECT 查询。 "
        "【使用场景】：当你已经通过 `lookup_medical_schema` 确定了物理表名和字段名，并构建好逻辑后，调用此工具获取真实审计证据。 "
        "【约束】：严禁猜测字段名！如果执行报错（如字段不存在），必须返回调用 `lookup_medical_schema` 重新核实，禁止在错误基础上盲目尝试。"
    )
    args_schema: Type[BaseModel] = SQLExecutionInput

    async def _arun(self, sql: str) -> Union[str, Dict[str, Any]]:
        from app.skills.security import SQLGuardian
        from domains.hsa.infra.db_conn import get_clickhouse_client
        from app.core.registry.schema_registry import schema_registry
        
        def _mask_sensitive_data(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            """脱敏字段列表从 SchemaRegistry 读取, 消灭硬编码"""
            sensitive_fields = schema_registry.get_sensitive_fields()
            for row in records:
                for field in sensitive_fields:
                    if field in row and row[field]:
                        val = str(row[field])
                        if len(val) > 4:
                            row[field] = f"{val[:3]}****{val[-4:]}"
            return records

        logger.info(f"🛡️ [Skill] Validating and Executing SQL...")
        
        try:
            # [V121.1] 物理验证与执行
            safe_sql = SQLGuardian.validate_sql(sql)
            client = get_clickhouse_client()
            result = await asyncio.to_thread(client.query, safe_sql)
            
            # [V121.1] 已经是 List[Dict]，直接取样并脱敏
            sample = result[:100]
            clean_records = _mask_sensitive_data(sample)
            
            # [V92.0] 强制 JSON 化处理：解决 Decimal 和 datetime 无法被 ast.literal_eval/json.loads 解析的问题
            import datetime
            from decimal import Decimal
            for row in clean_records:
                for k, v in row.items():
                    if isinstance(v, (datetime.datetime, datetime.date)):
                        row[k] = v.isoformat()
                    elif isinstance(v, Decimal):
                        row[k] = float(v)
            
            count = len(clean_records)
            logger.success(f"✅ [Skill] SQL execution succeeded, {count} records returned.")
            
            return {
                "status": "SUCCESS",
                "record_count": count,
                "records_sample": clean_records[:50],
                "methodology": f"自定义 SQL 取证查询。核查口径：{safe_sql[:200]}...",
                "sql_logic": safe_sql,
                "trace_hint": f"[SQL Execution] 执行物理查询 | 命中 {count} 条记录"
            }
            
        except Exception as e:
            error_msg = str(e)
            logger.warning(f"⚠️ [Skill] SQL execution failed: {error_msg}")
            return {
                "status": "ERROR",
                "error_message": error_msg,
                "suggestion": "Please review the error message. If a field does not exist, use lookup_medical_schema tool to find the correct field. If syntax is wrong, correct it."
            }

    def _run(self, sql: str) -> Union[str, Dict[str, Any]]:
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                return loop.create_task(self._arun(sql))
        except RuntimeError as exc:
            logger.debug(f"[SQLSafeExecutionSkill] No running event loop, using asyncio.run: {exc}")
        return asyncio.run(self._arun(sql))
