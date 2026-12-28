"""QuerySaaS public API."""
from .oracle_fusion import FusionConnection, fusionconnect, build_auth_header, execute_query, provision_bip_report, CountQueryResult
from .registry import connect, SUPPORTED_PROVIDERS, PLANNED_PROVIDERS
from .pipeline import LocalFileCopyResult, copy_fusion_to_local, copy_fusion_to_local_parallel, install_pipeline_methods
from .fbdi import install_fbdi_methods
from .sql import OracleSqlPlanner, SqlPlan, count_query, limit_query, page_query, validate_query
from .exceptions import *
install_pipeline_methods(FusionConnection)
install_fbdi_methods(FusionConnection)
# QUERYSAAS-FBDI-PACKAGE-GENERATOR-BEGIN
from .fbdi_package import (
    FUSION_RELEASE_SQL,
    READY_FOR_UPLOAD,
    FbdiPackageError,
    FusionReleaseDetectionError,
    FusionReleaseInfo,
    FbdiCsvInput,
    FbdiPackageMember,
    FbdiPackageResult,
    detect_fusion_release,
    load_fbdi_catalog_process,
    inspect_fbdi_package,
    build_fbdi_package_from_csvs,
    build_fbdi_sample_package,
    install_fbdi_package_methods,
)
install_fbdi_package_methods(FusionConnection)
# QUERYSAAS-FBDI-UNIFIED-IMPORT-BEGIN
from .fbdi_upload import (
    ERP_INTEGRATIONS_PATH,
    ERP_INTEGRATIONS_MEDIA_TYPE,
    IMPORT_SUBMITTED,
    IMPORT_OUTCOME_UNCERTAIN,
    DEFAULT_CALLBACK_URL,
    DEFAULT_NOTIFICATION_CODE,
    DEFAULT_JOB_OPTIONS,
    FbdiImportError,
    FbdiImportOutcomeUncertainError,
    FbdiImportRequest,
    FbdiImportBatchItemResult,
    FbdiImportBatchResult,
    FbdiImportSubmissionResult,
    submit_fbdi_import,
    submit_fbdi_imports_parallel,
    install_fbdi_import_methods,
)
install_fbdi_import_methods(FusionConnection)
# QUERYSAAS-FBDI-PARALLEL-MONITOR-BEGIN
from .fbdi_monitor import (
    FbdiMonitorError,
    FbdiMonitorRequest,
    FbdiMonitorItemResult,
    FbdiMonitorBatchResult,
    monitor_fbdi_import,
    monitor_fbdi_imports_parallel,
    monitor_fbdi_submission_batch,
    install_fbdi_monitor_methods,
)
install_fbdi_monitor_methods(FusionConnection)
# QUERYSAAS-FBDI-END-TO-END-BEGIN
from .fbdi_orchestration import (
    FbdiOrchestrationError,
    FbdiWorkflowRequest,
    FbdiWorkflowResult,
    FbdiWorkflowBatchItemResult,
    FbdiWorkflowBatchResult,
    run_fbdi_workflow,
    run_fbdi_workflows_parallel,
    install_fbdi_orchestration_methods,
)
install_fbdi_orchestration_methods(FusionConnection)
# QUERYSAAS-FBDI-END-TO-END-END
# QUERYSAAS-FBDI-PARALLEL-MONITOR-END
# QUERYSAAS-FBDI-UNIFIED-IMPORT-END
# QUERYSAAS-FBDI-PACKAGE-GENERATOR-END
__version__ = "0.3.9"
__all__=['connect','FusionConnection','fusionconnect','build_auth_header','execute_query','provision_bip_report','SUPPORTED_PROVIDERS','PLANNED_PROVIDERS','OracleSqlPlanner','SqlPlan','CountQueryResult','LocalFileCopyResult','copy_fusion_to_local','copy_fusion_to_local_parallel','count_query','limit_query','page_query','validate_query']
# QUERYSAAS-BIP-BEGIN
from .bip import install_bip_methods
install_bip_methods(FusionConnection)
# QUERYSAAS-BIP-END
# QUERYSAAS-AI-FOUNDATION-BEGIN
from .ai import (
    AiError,
    AiConfigurationError,
    AiSecurityError,
    AiAuthenticationError,
    AiProviderError,
    AiProviderProfile,
    AiResponse,
    DEFAULT_AI_BASE_URLS,
    SUPPORTED_AI_PROVIDERS,
    normalize_ai_base_url,
    redact_ai_context,
    test_ai_connection,
    generate_ai_text,
)
# QUERYSAAS-AI-FOUNDATION-END
# QUERYSAAS-AI-SQL-SAFETY-BEGIN
from .ai_sql import (
    AiSqlError,
    AiSqlExtractionError,
    AiSqlSafetyError,
    AiSqlClassification,
    AiSqlResult,
    extract_sql,
    classify_sql,
    enforce_read_only_sql,
    build_oracle_sql_prompt,
    generate_oracle_sql,
)
# QUERYSAAS-AI-SQL-SAFETY-END
# QUERYSAAS-AI-PROFILES-CONTEXT-BEGIN
from .ai_context import (
    AiProfileError,
    AiCredentialError,
    AiContextError,
    AiCredentialReference,
    AiNamedProfile,
    AiProfileStore,
    OracleSchemaContext,
    AiRequestPreview,
    extract_referenced_tables,
    validate_sql_schema_context,
    preview_ai_sql_request,
)
# QUERYSAAS-AI-PROFILES-CONTEXT-END
# QUERYSAAS-AI-SQL-REPAIR-BEGIN
from .ai_repair import (
    AiSqlRepairError,
    OracleErrorContext,
    AiSqlExplanation,
    AiSqlRepairResult,
    parse_oracle_error,
    compare_sql,
    build_sql_explanation_prompt,
    explain_oracle_sql,
    build_sql_repair_prompt,
    repair_oracle_sql,
)
# QUERYSAAS-AI-SQL-REPAIR-END
# QUERYSAAS-AI-0.3.0-BEGIN
from .ai_repair import AiSqlRepairError, OracleErrorContext, AiSqlExplanation, AiSqlRepairResult, parse_oracle_error, compare_sql, explain_oracle_sql, repair_oracle_sql
from .ai_enterprise import ENTERPRISE_DEFAULTS, enterprise_profile, generate_enterprise_text
from .ai_runtime import AiCancelledError, AiCancellationToken, AiRetryPolicy, AiUsageTelemetry, generate_ai_text_resilient, iter_sse_text
# QUERYSAAS-AI-0.3.0-END
from .local_data import LocalDataFile, LocalSqlResult, LocalDataLibrary, open_data_library


from .network_retry import (
    NetworkRetryPolicy,
    install_network_retry_methods,
    retry_network_call,
    validate_retry_options,
    wrap_retryable_network_function,
)

# Apply retries only after pipeline, BI Publisher, and FBDI methods are registered.
install_network_retry_methods(FusionConnection)

# Preserve standalone public functions while exposing the same retry contract.
execute_query = wrap_retryable_network_function(execute_query, "execute_query")
copy_fusion_to_local = wrap_retryable_network_function(
    copy_fusion_to_local,
    "copy_fusion_to_local",
)
copy_fusion_to_local_parallel = wrap_retryable_network_function(
    copy_fusion_to_local_parallel,
    "copy_fusion_to_local_parallel",
)


from .parallel_parts import ParallelExecutionPlan, PartFileCopyResult, plan_parallel_execution, copy_fusion_query_to_parts
from .fusion_api import FusionModeDecision, LEGACY_METHOD_MAP, install_unified_fusion_methods
install_unified_fusion_methods(FusionConnection)

# QUERYSAAS-AI-DUCKDB-SQL-EXPORTS-BEGIN
from .ai_sql import (
    DUCKDB_EXECUTION_TARGET,
    ORACLE_FUSION_EXECUTION_TARGET,
    normalize_sql_execution_target,
    build_duckdb_sql_prompt,
    classify_duckdb_sql,
    generate_duckdb_sql,
)
# QUERYSAAS-AI-DUCKDB-SQL-EXPORTS-END

# QUERYSAAS-AI-AUTO-MODEL-DISCOVERY-EXPORTS-BEGIN
from .ai import (
    AiModelInfo,
    AiProviderSetupResult,
    normalize_openai_compatible_api_root,
    list_ai_models_from_url,
    select_default_ai_model,
    configure_openai_compatible_provider,
)
# QUERYSAAS-AI-AUTO-MODEL-DISCOVERY-EXPORTS-END

# QUERYSAAS-FUSION-ENVIRONMENT-BEGIN
from .environment import FusionEnvironment, detect_fusion_environment, install_environment_methods
install_environment_methods(FusionConnection)
# QUERYSAAS-FUSION-ENVIRONMENT-END

# QUERYSAAS-FUSION-TRANSPORT-BEGIN
from .fusion_transport import (
    FusionTransportError, FusionTransportAuthenticationError,
    FusionTransportAuthorizationError, FusionTransportTimeoutError,
    FusionTransportResponseError, FusionSoapFaultError,
    FusionTransportResponse, call_rest_api, call_soap_api,
    install_fusion_transport_methods,
)
install_fusion_transport_methods(FusionConnection)
# QUERYSAAS-FUSION-TRANSPORT-END
# QUERYSAAS-HDL-PIPELINE-BEGIN
from .hdl_package import HdlPackageError, HdlPackageMember, HdlPackageResult, detect_hdl_object, build_hdl_package
from .hdl_api import HdlApiError, HdlAuthenticationError, HdlAuthorizationError, HdlTimeoutError, HdlSubmissionResult, install_hdl_api_methods
from .hdl_orchestration import HdlPipelineError, HdlPipelineStep, HdlPipelineStepResult, HdlPipelineResult, run_hdl_pipeline, install_hdl_orchestration_methods
install_hdl_api_methods(FusionConnection)
install_hdl_orchestration_methods(FusionConnection)
# QUERYSAAS-HDL-PIPELINE-END
