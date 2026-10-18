from typing_extensions import Literal
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, model_validator
from typing import Optional, Dict, Any, Union
from dotenv import load_dotenv
import traceback
import json
import logging
import yaml
import os
from datetime import datetime
from pathlib import Path

from aios.hooks.modules.llm import useCore
from aios.hooks.modules.memory import useMemoryManager
from aios.hooks.modules.storage import useStorageManager
from aios.hooks.modules.tool import useToolManager
from aios.hooks.modules.agent import useFactory
from aios.hooks.modules.scheduler import fifo_scheduler_nonblock as fifo_scheduler
from aios.hooks.modules.scheduler import rr_scheduler_nonblock as rr_scheduler

from aios.syscall.syscall import useSysCall
from aios.config.config_manager import config
from aios.memory.context_injector import ContextInjector
from aios.memory.conversation_extractor import ConversationExtractor

from cerebrum.llm.apis import LLMQuery, LLMResponse

from cerebrum.memory.apis import MemoryQuery, MemoryResponse

from cerebrum.tool.apis import ToolQuery, ToolResponse

from cerebrum.storage.apis import StorageQuery, StorageResponse

# Kernel-side reward syscall schema (not part of the Cerebrum SDK's
# MemoryQuery.operation_type Literal). Exposed over a dedicated HTTP
# endpoint so callers can submit rewards without any SDK change.
from aios.memory.schemas import ReportRewardQuery, ReportRewardResponse

from fastapi.middleware.cors import CORSMiddleware

import asyncio

import uvicorn

import copy

load_dotenv()

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Modify this in production!
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Store component configurations and instances
global active_components 
active_components = {
    "llm": None,
    "storage": None,
    "memory": None,
    "tool": None
}

global selected_llms
selected_llms = {
    "llms": []
}

execute_request, SysCallWrapper, syscall_executor = useSysCall()

# Configure the root logger
# Kernel log file at the repo root. Opened in "w" mode so every fresh
# kernel start produces a current, actively-written log (rather than
# silently appending to a stale file or relying on a shell redirect
# that launch_kernel.sh does not wire up). The console StreamHandler is
# preserved so existing console-logging behavior is unchanged.
_KERNEL_LOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "kernel.log",
)

logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),  # Output to console
    ]
)

# Explicitly attach the kernel-log FileHandler to the ROOT logger.
# We do NOT rely on basicConfig's handlers= for the file sink: several
# imported modules (e.g. aios.scheduler.fifo_scheduler,
# aios.llm_core.adapter/utils) call logging.basicConfig() at import
# time, and those imports run above before this block. Once the root
# logger has any handler, a later basicConfig() is a silent no-op, so a
# FileHandler passed to basicConfig here would never be attached. Adding
# it directly to the root logger is order-independent and idempotent.
_root_logger = logging.getLogger()
_root_logger.setLevel(logging.DEBUG)
if not any(
    isinstance(h, logging.FileHandler)
    and getattr(h, "baseFilename", None)
    == os.path.abspath(_KERNEL_LOG_PATH)
    for h in _root_logger.handlers
):
    _kernel_file_handler = logging.FileHandler(
        _KERNEL_LOG_PATH, mode="w"
    )
    _kernel_file_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )
    )
    _root_logger.addHandler(_kernel_file_handler)

logger = logging.getLogger(__name__)
logger.info("Kernel logging to %s", _KERNEL_LOG_PATH)

class LLMConfig(BaseModel):
    llm_name: str
    max_gpu_memory: dict | None = None
    eval_device: str = "cuda:0"
    max_new_tokens: int = 2048
    log_mode: str = "INFO"
    llm_backend: str = "default"
    api_key: str | None = None


class StorageConfig(BaseModel):
    root_dir: str = "root"
    use_vector_db: bool = False
    vector_db_config: Optional[Dict[str, Any]] = None


class MemoryConfig(BaseModel):
    memory_limit: int = 104857600  # 100MB in bytes
    eviction_k: int = 10
    custom_eviction_policy: Optional[str] = None


class ToolManagerConfig(BaseModel):
    allowed_tools: Optional[list[str]] = None
    custom_tools: Optional[Dict[str, Any]] = None


class SchedulerConfig(BaseModel):
    log_mode: str = "INFO"
    max_workers: int = 64
    custom_syscalls: Optional[Dict[str, Any]] = None

class AgentSubmit(BaseModel):
    agent_id: str
    agent_config: Dict[str, Any]

class QueryRequest(BaseModel):
    agent_name: str
    query_type: Literal["llm", "tool", "storage", "memory"]
    query_data: LLMQuery | ToolQuery | StorageQuery | MemoryQuery
    # Optional per-request end-user identity for memory scoping.
    # When provided, context injection uses this instead of the
    # global latest_user_id, preventing cross-user contamination
    # in multi-user scenarios.
    user_id: Optional[str] = None
    # Optional per-request trial identifier (benchmark harness only).
    # Threaded to the ContextInjector so the retrieve gate can key
    # reward decisions to the trial. None in live chat. Mirrors user_id.
    trial_id: Optional[str] = None
    # Optional per-request run identifier (Subtask 8). The harness
    # threads its --run-id here so the kernel's episode log is scoped to
    # the run (logs/episodes/<run_id>.jsonl). None in live chat — the
    # episode logger then falls back to the kernel per-process run id.
    # Mirrors trial_id / user_id.
    run_id: Optional[str] = None

    @model_validator(mode='before')
    def convert_query_data(cls, data: Any) -> Any:
        if isinstance(data, dict):
            query_type = data.get('query_type')
            query_data = data.get('query_data')

            if not query_type or not query_data:
                return data

            # Promote user_id from nested query_data to the
            # top-level field when no top-level user_id is
            # provided.  Some SDK callers send user_id inside
            # query_data; without this promotion it would be
            # silently dropped because LLMQuery does not
            # declare a user_id field.
            if (
                isinstance(query_data, dict)
                and not data.get('user_id')
                and query_data.get('user_id')
            ):
                data['user_id'] = query_data['user_id']

            # Same promotion for trial_id: the SDK's LLMQuery.model_dump()
            # nests trial_id inside query_data. The kernel's LLMQuery
            # reconstruction (below) drops unknown fields, so promote it
            # to the top level here, exactly as user_id is handled.
            if (
                isinstance(query_data, dict)
                and not data.get('trial_id')
                and query_data.get('trial_id')
            ):
                data['trial_id'] = query_data['trial_id']

            # Same promotion for run_id (Subtask 8): the SDK nests run_id
            # inside query_data; promote it to the top level so the
            # kernel's LLMQuery reconstruction (which drops unknown
            # fields) does not lose it. Mirrors trial_id / user_id.
            if (
                isinstance(query_data, dict)
                and not data.get('run_id')
                and query_data.get('run_id')
            ):
                data['run_id'] = query_data['run_id']

            type_mapping = {
                'llm': LLMQuery,
                'tool': ToolQuery,
                'storage': StorageQuery,
                'memory': MemoryQuery
            }

            target_type = type_mapping.get(query_type)
            if target_type and isinstance(query_data, dict) and not isinstance(query_data, target_type):
                try:
                    data['query_data'] = target_type(**query_data)
                except Exception as e:
                    # Handle potential validation errors if needed
                    # For now, just pass the original data
                    pass
        return data


class ReportRewardRequest(BaseModel):
    """HTTP body for the ``POST /memory/report_reward`` endpoint.

    This is the reverse-direction reward channel: a completed trial's
    judge reward flowing back into the kernel to update the adaptive
    memory policy's LinUCB bandits. It has its own endpoint (rather than
    riding ``/query``) because the Cerebrum SDK's ``MemoryQuery`` cannot
    represent ``operation_type="report_reward"`` — keeping it separate
    means no SDK change is required to submit a reward.

    Fields mirror ``aios.memory.schemas.ReportRewardQuery``:
        agent_name: The agent/source reporting the reward.
        memory_ids_involved: IDs of the memories that contributed to
            the trial (the arms whose reward is being reported).
        reward_value: Scalar judge reward for the trial.
        trial_metadata: Arbitrary per-trial context (e.g. trial_id).
    """

    agent_name: str
    memory_ids_involved: list[str] = []
    reward_value: float
    trial_metadata: Dict[str, Any] = {}

def initialize_llm_cores(config: dict) -> Any:
    """Initialize LLM core with configuration."""
    try:
        llm_configs = config.get("models", [])
        if not llm_configs:
            raise ValueError("No LLM models configured")
            
        log_mode = config.get("log_mode", "console")
        use_context_manager = config.get("use_context_manager", False)
        # model = models[0]  # Currently using first model as default
        
        llms = useCore(
            llm_configs=llm_configs,
            log_mode=log_mode,
            use_context_manager=use_context_manager
        )
        
        if llms:
            print("✅ LLM cores initialized")
            return llms
        raise ValueError("LLM core initialization returned None")
        
    except Exception as e:
        print(f"⚠️ Error initializing LLM core: {str(e)}")
        return None

def initialize_storage_manager(storage_config: dict) -> Any:
    """Initialize storage manager with configuration."""
    try:
        storage_manager = useStorageManager(
            root_dir=storage_config.get("root_dir", "root"),
            use_vector_db=storage_config.get("use_vector_db", True),
            **(storage_config.get("vector_db_config", {}) or {}),
        )
        print("✅ Storage manager initialized")
        return storage_manager
    except Exception as e:
        print(f"❌ Storage setup failed: {str(e)}")
        raise Exception(f"Failed to initialize storage manager: {str(e)}")

def initialize_memory_manager(memory_config: dict, storage_manager: Any) -> Any:
    """Initialize memory manager with configuration."""
    try:
        memory_manager = useMemoryManager(
            log_mode=memory_config.get("log_mode", "console"),
        )
        print("✅ Memory manager initialized")
        return memory_manager
    except Exception as e:
        print(f"❌ Memory setup failed: {str(e)}")
        raise Exception(f"Failed to initialize memory manager: {str(e)}")

def initialize_tool_manager() -> Any:
    """Initialize tool manager."""
    try:
        print("\n[DEBUG] ===== Setting up Tool Manager =====")
        tool_manager = useToolManager()
        print("✅ Tool manager initialized")
        return tool_manager
    except Exception as e:
        error_msg = str(e)
        stack_trace = traceback.format_exc()
        print(f"[ERROR] Tool Manager Setup Failed: {error_msg}")
        print(f"[ERROR] Stack Trace:\n{stack_trace}")
        raise Exception({
            "error": "Failed to initialize tool manager",
            "message": error_msg,
            "traceback": stack_trace
        })

def initialize_scheduler(components: dict, scheduler_config: dict) -> Any:
    """Initialize scheduler with components and configuration."""
    try:
        # Get use_context setting from llms config
        llms_config = config.get_llms_config()
        use_context = llms_config.get("use_context_manager", False)

        # Check if trying to use FIFO scheduler with context management
        # if use_context and isinstance(scheduler_config.get("scheduler_type"), str) and scheduler_config.get("scheduler_type").lower() == "fifo":
        #     raise ValueError("FIFO scheduler cannot be used with context management enabled. Please either disable context management or use Round Robin scheduler.")

        # Round Robin scheduler
        if use_context:
            scheduler = rr_scheduler(
                llm=components["llms"],   
                memory_manager=components["memory"],
                storage_manager=components["storage"],
                tool_manager=components["tool"],
                log_mode=scheduler_config.get("log_mode", "console"),
                get_llm_syscall=None,
                get_memory_syscall=None,
                get_storage_syscall=None,
                get_tool_syscall=None,
            )
        else:
            scheduler = fifo_scheduler(
                llm=components["llms"],   
                memory_manager=components["memory"],
                storage_manager=components["storage"],
                tool_manager=components["tool"],
                log_mode=scheduler_config.get("log_mode", "console"),
                get_llm_syscall=None,
                get_memory_syscall=None,
                get_storage_syscall=None,
                get_tool_syscall=None,
            )
        scheduler.start()
        print("✅ Scheduler initialized and started")
        return scheduler
    
    except Exception as e:
        print(f"❌ Scheduler setup failed: {str(e)}")
        raise Exception(f"Failed to initialize scheduler: {str(e)}")

def initialize_agent_factory(agent_factory_config: dict) -> dict:
    """Initialize agent factory with configuration."""
    try:
        submit_agent, await_agent_execution = useFactory(
            log_mode=agent_factory_config.get("log_mode", "console"),
            max_workers=agent_factory_config.get("max_workers", 64)
        )
        print("✅ Agent factory initialized")
        return {
            "submit": submit_agent,
            "await": await_agent_execution,
        }
    except Exception as e:
        print(f"❌ Agent factory setup failed: {str(e)}")
        raise Exception(f"Failed to initialize agent factory: {str(e)}")

def initialize_components() -> dict:
    """Initialize all components with proper error handling and dependencies."""
    components = {
        "llms": None,
        "storage": None,
        "memory": None,
        "tool": None,
        "scheduler": None,
        "factory": None
    }
    
    try:
        # Load configurations
        llms_config = config.get_llms_config()
        storage_config = config.get_storage_config()
        memory_config = config.get_memory_config()
        scheduler_config = config.get_scheduler_config()
        agent_factory_config = config.get_agent_factory_config()

        # Initialize components in order of dependency
        components["llms"] = initialize_llm_cores(llms_config)
        components["storage"] = initialize_storage_manager(storage_config)
        
        if not components["storage"]:
            raise Exception("Storage manager must be initialized first")
        print(memory_config)
        components["memory"] = initialize_memory_manager(memory_config, components["storage"])
        print("memory manager: ", components["memory"])

        # Wire up personalization components for mem0 provider
        provider_type = memory_config.get("provider", "in-house")
        if provider_type == "mem0" and components["memory"]:
            try:
                syscall_executor.context_injector = (
                    ContextInjector(
                        components["memory"], memory_config
                    )
                )
                syscall_executor.conversation_extractor = (
                    ConversationExtractor(
                        components["memory"], memory_config
                    )
                )
                # Usage labeler (Subtask 9): post-response OBSERVER that
                # labels whether each injected memory was used, off the
                # request path. Reuses the manager's shared MiniLM model
                # (no new model loaded) and the process episode logger.
                from aios.memory.learner import (
                    UsageLabelerRunner, get_episode_logger,
                )
                _ep_logger = get_episode_logger(memory_config)
                syscall_executor.usage_labeler = (
                    UsageLabelerRunner.from_config(
                        memory_config,
                        _ep_logger,
                        model_getter=type(
                            components["memory"]
                        )._get_redundancy_model,
                    )
                )
                # Miss-attribution subscriber (Subtask 11): the first
                # EpisodeLogger subscriber. It buffers each trial's events
                # and, when a reward with missing_facts arrives, emits one
                # ``miss`` event per missing fact (off the request path,
                # never raises). Registered once, here, on the process
                # episode logger.
                try:
                    from aios.memory.learner.miss_subscriber import (
                        register_miss_subscriber,
                    )
                    register_miss_subscriber(_ep_logger)
                except Exception as _mse:
                    print(f"⚠️ miss-attribution subscriber setup "
                          f"failed (non-fatal): {_mse}")
                # Write tiers (Subtask 12): opens the learner sidecar and
                # registers the subscriber that keeps the shadow store
                # (rejected writes) and runs the probation lifecycle
                # (promote on use, expire into shadow) off the request
                # path. Config was already validated by MemoryManager.
                try:
                    from aios.memory.learner.write_tiers import (
                        register_write_tiers,
                    )
                    register_write_tiers(
                        components["memory"], _ep_logger, memory_config
                    )
                except Exception as _wte:
                    print(f"⚠️ write-tier subscriber setup "
                          f"failed (non-fatal): {_wte}")
                # Fast loop (Subtask 14): per-trial statistics updates
                # in the learner sidecar, on a background worker (off
                # the request path, never raises). Off by default
                # (memory.gate_learner.fast_loop.enabled). Registered
                # after the miss and write-tier subscribers, so it sees
                # their miss / tier events.
                try:
                    from aios.memory.learner.fast_loop import (
                        register_fast_loop,
                    )
                    if register_fast_loop(
                        components["memory"], _ep_logger, memory_config
                    ):
                        print("✅ Fast loop enabled")
                except Exception as _fle:
                    print(f"⚠️ fast-loop subscriber setup "
                          f"failed (non-fatal): {_fle}")
                # Batch loop (Subtask 16): in gate_policy.mode learner,
                # a fast-loop trial hook that proposes, guards and rolls
                # back the learner's settings (off the request path).
                try:
                    from aios.memory.learner.batch_loop import (
                        register_batch_loop,
                    )
                    if register_batch_loop(
                        components["memory"], _ep_logger, memory_config
                    ):
                        print("✅ Batch loop enabled (learner mode)")
                except Exception as _ble:
                    print(f"⚠️ batch-loop setup failed: {_ble}")
                # Hand the executor a direct reference to the
                # MemoryManager so ``_execute_syscall`` can stamp
                # ``barrier_seq`` / ``barrier_snapshot`` on memory
                # syscalls at acceptance time (see
                # ``MemoryWriteBarrier``). The executor falls back
                # to ``context_injector.memory_manager`` when this
                # attribute is unset, so launch wiring stays
                # robust to ordering changes.
                syscall_executor.memory_manager = components["memory"]
                print(
                    "✅ Personalization components "
                    "(ContextInjector, ConversationExtractor) "
                    "initialized"
                )
            except Exception as e:
                print(
                    f"⚠️ Personalization setup failed "
                    f"(non-fatal): {str(e)}"
                )
                syscall_executor.context_injector = None
                syscall_executor.conversation_extractor = None
                syscall_executor.usage_labeler = None
                syscall_executor.memory_manager = None

        components["tool"] = initialize_tool_manager()

        # Verify required components
        required_components = ["llms", "memory", "storage", "tool"]
        missing_components = [
            comp for comp in required_components if not components[comp]
        ]
        
        if missing_components:
            raise Exception(f"Missing required components: {', '.join(missing_components)}")

        # Initialize scheduler and agent factory
        components["scheduler"] = initialize_scheduler(components, scheduler_config)
        components["factory"] = initialize_agent_factory(agent_factory_config)

        print("✅ All components initialized successfully")
        return components

    except Exception as e:
        print(f"❌ Component initialization failed: {str(e)}")
        raise

# Initialize components when starting up
active_components = None

def _ensure_initialized():
    global active_components
    if active_components is None:
        active_components = initialize_components()
    return active_components

# Initialize on first import (uvicorn worker)
_ensure_initialized()

def restart_kernel():
    """Restart kernel service and reload configuration"""
    try:
        # Clean up existing components
        # for component in ["llms", "memory", "storage", "tool"]:
        #     if active_components[component]:
        #         if hasattr(active_components[component], "cleanup"):
        #             active_components[component].cleanup()
        #         active_components[component] = None
        
        # Initialize new components
        active_components = initialize_components()
        if not active_components:
            raise Exception("Failed to initialize components")
            
        print("✅ All components reinitialized successfully")
        
    except Exception as e:
        print(f"❌ Error restarting kernel: {str(e)}")
        print(f"Stack trace: {traceback.format_exc()}")
        raise

@app.get("/status")
async def get_server_status():
    """Check if the server is running and core components are initialized."""
    inactive_components = [
        component for component, instance in active_components.items() if not instance
    ]
    
    if not inactive_components:
        return {"status": "ok", "message": "All core components are active."}
    else:
        return {
            "status": "warning",
            "message": f"Server is running, but some components are inactive: {', '.join(inactive_components)}",
            "inactive_components": inactive_components
        }



@app.post("/user/select/llms")
async def select_llm(request: Request):
    """Select the LLM to use"""
    data = await request.json()
    logger.info(f"Received select LLM request: {data}")

    if data:
        # The request contract is {"llms": [{"name", "backend"}, ...]}.
        # Store the inner list, not the whole body — writing the whole
        # body double-nested it as {"llms": {"llms": [...]}}, which then
        # broke every reader of selected_llms["llms"]. Guard with
        # .get("llms", []) so a malformed body degrades to "nothing
        # selected" rather than KeyError-ing the endpoint.
        selected_llms["llms"] = copy.deepcopy(data.get("llms", []))
        return {"status": "success", "message": f"LLMs {selected_llms['llms']} selected"}
    else:
        return {"status": "warning", "message": "No LLM selected"}

@app.get("/user/selected/llms")
async def check_selected_llms():
    """Check if the LLM is selected"""
    if len(selected_llms["llms"]) > 0:
        return {"status": "success", "message": f"LLM {selected_llms['llms']} selected"}
    else:
        return {"status": "warning", "message": "No LLM selected"}
    
@app.get("/get/mcp/server")
async def get_mcp_server():
    """Get the MCP server"""
    mcp_server_script_path = config.get_mcp_server_script_path()
    if os.path.exists(mcp_server_script_path):
        return {
            "status": "success",
            "path": mcp_server_script_path
        }
    else:
        return {"status": "warning", "message": "MCP server not found"}


@app.post("/core/refresh")
async def refresh_configuration():
    """Refresh all component configurations"""
    try:
        logger.info("Received refresh request")
        config.refresh()
        logger.info("Configuration reloaded")
        restart_kernel()
        logger.info("Kernel restarted")
        return {
            "status": "success", 
            "message": "Configuration refreshed and components reinitialized"
        }
    except Exception as e:
        print(f"Error during refresh: {str(e)}")
        raise HTTPException(
            status_code=500, 
            detail=f"Failed to refresh configuration: {str(e)}"
        )

@app.get("/core/status")
async def get_status():
    """Get the status of all core components."""
    return {
        component: "active" if instance else "inactive"
        for component, instance in active_components.items()
    }


@app.get("/core/llms/check")
async def check_llms():
    """Check if what LLM cores are initialized."""
    return {
        active_components["llms"]
    }

@app.get("/core/llms/list")
async def list_llms():
    """List the names of configured LLMs."""
    if not active_components["llms"]:
        return {
            "status": "warning",
            "message": "LLM core not initialized",
            "llms": []
        }
    try:
        llm_configs = config.get_llms_config().get("models", [])
        
        return {
            "status": "success",
            "llms": llm_configs
        }
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to list LLMs: {str(e)}"
        )

# Add new constant for proc directory
PROC_DIR = Path("proc")

# Create proc directory if it doesn't exist
PROC_DIR.mkdir(exist_ok=True)

def save_agent_process_info(agent_id: str, execution_id: int, config: Dict[str, Any]):
    try:
        process_info = {
            "agent_id": agent_id,
            "execution_id": execution_id,
            "status": "running",
            "start_time": datetime.now().isoformat(),
            "config": config,
            "task": config.get("task", "No task specified")
        }
        
        proc_file = PROC_DIR / f"{execution_id}.json"
        with open(proc_file, "w") as f:
            json.dump(process_info, f, indent=2)
            
    except Exception as e:
        print(f"Failed to save process info: {str(e)}")
        # Don't raise exception - this is not critical functionality

def update_agent_process_status(execution_id: int, status: str, result: Any = None):
    try:
        proc_file = PROC_DIR / f"{execution_id}.json"
        if not proc_file.exists():
            return
            
        with open(proc_file) as f:
            process_info = json.load(f)
            
        process_info["status"] = status
        if status == "completed":
            process_info["end_time"] = datetime.now().isoformat()
            process_info["result"] = result
            
        with open(proc_file, "w") as f:
            json.dump(process_info, f, indent=2)
            
    except Exception as e:
        print(f"Failed to update process status: {str(e)}")

@app.get("/agents/ps")
async def list_agent_processes():
    """List all agent processes and their status"""
    try:
        processes = []
        for proc_file in PROC_DIR.glob("*.json"):
            try:
                with open(proc_file) as f:
                    process_info = json.load(f)
                processes.append(process_info)
            except Exception as e:
                print(f"Failed to read process file {proc_file}: {str(e)}")
                continue
                
        # Sort by execution ID
        processes.sort(key=lambda x: x["execution_id"])
        
        return {
            "status": "success",
            "processes": processes
        }
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to list processes: {str(e)}"
        )

@app.post("/agents/submit")
async def submit_agent(config: AgentSubmit):
    """Submit an agent for execution using the agent factory."""
    # breakpoint()
    if "factory" not in active_components or not active_components["factory"]:
        raise HTTPException(status_code=400, detail="Agent factory not initialized")

    try:
        print(f"\n[DEBUG] ===== Agent Submission =====")
        print(f"[DEBUG] Agent ID: {config.agent_id}")
        print(f"[DEBUG] Task: {config.agent_config.get('task', 'No task specified')}")
        
        _submit_agent = active_components["factory"]["submit"]
        execution_id = _submit_agent(
            agent_name=config.agent_id, task_input=config.agent_config["task"]
        )
        
        save_agent_process_info(
            agent_id=config.agent_id,
            execution_id=execution_id,
            config=config.agent_config
        )
        
        return {
            "status": "success",
            "execution_id": execution_id,
            "message": f"Agent {config.agent_id} submitted for execution"
        }
        
    except Exception as e:
        error_msg = str(e)
        stack_trace = traceback.format_exc()
        print(f"[ERROR] Agent submission failed: {error_msg}")
        print(f"[ERROR] Stack Trace:\n{stack_trace}")
        raise HTTPException(
            status_code=500,
            detail={
                "error": "Failed to submit agent",
                "message": error_msg,
                "traceback": stack_trace
            }
        )


@app.get("/agents/{execution_id}/status")
async def get_agent_status(execution_id: int):
    """Get the status of a submitted agent."""
    if "factory" not in active_components or not active_components["factory"]:
        raise HTTPException(status_code=400, detail="Agent factory not initialized")
    try:
        print(f"\n[DEBUG] ===== Checking Agent Status =====")
        print(f"[DEBUG] Execution ID: {execution_id}")

        await_execution = active_components["factory"]["await"]
        try:
            result = await_execution(int(execution_id))
        except FileNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e))

        if result is None:
            return {
                "status": "running",
                "message": "Execution in progress",
                "execution_id": execution_id
            }
            
        update_agent_process_status(execution_id, "completed", result)
        
        return {
            "status": "completed",
            "result": result,
            "execution_id": execution_id
        }
    except HTTPException:
        raise
    except Exception as e:
        error_msg = str(e)
        stack_trace = traceback.format_exc()
        print(f"[ERROR] Failed to get agent status: {error_msg}")
        print(f"[ERROR] Stack Trace:\n{stack_trace}")

        # Convert unhandled errors to HTTP 500
        raise HTTPException(
            status_code=500,
            detail={
                "error": "Failed to get agent status",
                "message": error_msg,
                "traceback": stack_trace
            }
        )

@app.post("/core/cleanup")
async def cleanup_components():
    """Clean up all active components."""
    try:
        # Clean up in reverse order of dependency
        if active_components.get("scheduler") and hasattr(active_components["scheduler"], "stop"):
            active_components["scheduler"].stop()
        active_components["scheduler"] = None

        # Updated to call cleanup on tool manager
        if active_components.get("tool") and hasattr(active_components["tool"], "cleanup"):
            active_components["tool"].cleanup()
        active_components["tool"] = None
        
        # Keep other cleanups as they were
        for component in ["memory", "storage", "llms"]:
            if active_components.get(component):
                if hasattr(active_components[component], "cleanup"):
                    active_components[component].cleanup()
                active_components[component] = None

        # for proc_file in PROC_DIR.glob("*.json"):
        #     try:
        #         proc_file.unlink()
        #     except Exception as e:
        #         print(f"Failed to remove process file {proc_file}: {str(e)}")

        return {"status": "success", "message": "All components cleaned up"}
    except Exception as e:
        # print(e)
        print(f"Failed to cleanup components: {str(e)}")
        raise HTTPException(
            status_code=500, detail=f"Failed to cleanup components: {str(e)}"
        )


@app.post("/query")
async def handle_query(request: QueryRequest):
    try:
        if request.query_type == "llm":
            query_required_llms = request.query_data.llms
            if query_required_llms is None:
                if len(selected_llms["llms"]) > 0:
                    query_required_llms = copy.deepcopy(selected_llms["llms"])
                
            else:
                if len(selected_llms["llms"]) > 0:
                    # Check if selected LLMs contain all required LLMs
                    for required_llm in query_required_llms:
                        if not any(required_llm["name"] == sel["name"] and required_llm["backend"] == sel["backend"] 
                                for sel in selected_llms["llms"]):
                            raise ValueError(f"Required LLM {required_llm['name']} from {required_llm['backend']} is not selected")
                        
            query = LLMQuery(
                llms=query_required_llms,
                messages=request.query_data.messages,
                tools=request.query_data.tools,
                action_type=request.query_data.action_type,
                message_return_type=request.query_data.message_return_type,
            )
            # Attach per-request user_id so context injection can
            # scope memory retrieval to the correct end-user.
            # This private attr avoids modifying the Cerebrum SDK.
            if request.user_id:
                query._request_user_id = request.user_id
                logger.debug(
                    "LLM query request_user_id=%s",
                    request.user_id,
                )
            # Attach per-request trial_id (benchmark harness) so the
            # ContextInjector can thread it onto its retrieve query,
            # letting the retrieve gate key decisions to the trial.
            # Private attr avoids modifying the Cerebrum SDK's kernel-
            # side LLMQuery reconstruction. Mirrors _request_user_id.
            if request.trial_id:
                query._request_trial_id = request.trial_id
                logger.debug(
                    "LLM query request_trial_id=%s",
                    request.trial_id,
                )
            # Attach per-request run_id (Subtask 8) so the episode log is
            # scoped to the harness run. Private attr, same rationale as
            # _request_trial_id / _request_user_id.
            if request.run_id:
                query._request_run_id = request.run_id
                logger.debug(
                    "LLM query request_run_id=%s",
                    request.run_id,
                )
            result_dict = await asyncio.to_thread(
                execute_request, # The method to call
                request.agent_name,               # First arg to execute_request
                query                # Second arg to execute_request
            )
            
            return result_dict
        
        elif request.query_type == "storage":
            query = StorageQuery(
                params=request.query_data.params,
                operation_type=request.query_data.operation_type
            )
            return execute_request(request.agent_name, query)
        elif request.query_type == "tool":
            query = ToolQuery(
                params=request.query_data.params,
                operation_type=request.query_data.operation_type
            )
            return execute_request(request.agent_name, query)
        elif request.query_type == "memory":
            _mem_params = request.query_data.params or {}
            logger.info(
                "MEMORY QUERY RECEIVED: agent=%s, op=%s, "
                "metadata_user_id=%s",
                request.agent_name,
                request.query_data.operation_type,
                _mem_params.get("user_id")
                or _mem_params.get("metadata", {}).get("user_id")
                or "<none>",
            )
            query = MemoryQuery(
                params=request.query_data.params,
                operation_type=request.query_data.operation_type
            )
            return execute_request(request.agent_name, query)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/memory/report_reward")
async def report_reward(request: ReportRewardRequest):
    """Submit a completed trial's judge reward to the adaptive policy.

    Reverse-direction memory syscall: builds a ``ReportRewardQuery`` and
    dispatches it through the same ``execute_request`` path as other
    memory syscalls (enqueued on the memory queue, executed by the
    scheduler, handled by ``MemoryManager.report_reward`` which replays
    the reward into the LinUCB bandits).

    Requires ``memory.adaptive_policy.enabled: true`` for the reward to
    actually update the bandits; when disabled the kernel accepts the
    request and returns success without doing anything (the handler is a
    safe no-op), so callers can always report rewards regardless of
    whether the policy is on.

    Returns a JSON object with ``success`` and (on failure) ``error``.
    """
    try:
        query = ReportRewardQuery(
            memory_ids_involved=request.memory_ids_involved,
            reward_value=request.reward_value,
            trial_metadata=request.trial_metadata,
        )
        result = await asyncio.to_thread(
            execute_request,
            request.agent_name,
            query,
        )
        # execute_request returns the syscall timing-metrics dict with
        # the ReportRewardResponse under "response".
        response = (
            result.get("response")
            if isinstance(result, dict)
            else result
        )
        success = bool(getattr(response, "success", False))
        error = getattr(response, "error", None)
        return {
            "success": success,
            "error": error,
            "memory_ids_involved": request.memory_ids_involved,
            "reward_value": request.reward_value,
        }
    except Exception as e:
        logger.error("report_reward failed: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/memory/gating_status")
async def get_memory_gating_status():
    """Report live memory-gating configuration state.

    Read-only view of which memory-gating variant is active on the
    running MemoryManager, for trial/experiment verification. The two
    variants are mutually exclusive by convention; the adaptive path
    wins if both flags are somehow true.

    Placed next to ``/memory/report_reward`` (both unprefixed
    ``/memory/...`` routes) rather than under ``/core/...`` so the two
    memory-policy endpoints sit together.
    """
    if "memory" not in active_components or not active_components["memory"]:
        raise HTTPException(
            status_code=400, detail="Memory manager not initialized"
        )
    mm = active_components["memory"]
    # Subtask 6: gating now runs through a single pluggable GatePolicy
    # (mm.gate_policy) selected by memory.gate_policy.mode. The legacy
    # boolean fields below are DERIVED from the effective mode so that
    # Cerebrum's pre-flight (which reads them read-only) keeps working
    # UNCHANGED — no Cerebrum change required.
    policy = getattr(mm, "gate_policy", None)
    mode = getattr(mm, "_gate_policy_mode", "none")
    status = policy.status() if policy is not None else {}
    # ``static_thresholds_config`` provenance: sourced from the static
    # policy's status() when static is active, else the empty dict (the
    # non-static modes carry no static config), matching the old
    # behavior where the field was populated only under static gating.
    static_cfg = status.get("static_thresholds_config", {})
    return {
        # --- Backward-compatible legacy fields (derived from mode) ---
        "adaptive_policy_enabled": (mode == "linucb"),
        "static_thresholds_enabled": (mode == "static"),
        # Provenance for trial runs: the raw ``memory.static_thresholds``
        # config block (JSON-serializable primitives only), so a trial
        # can record exactly which threshold values were live.
        "static_thresholds_config": static_cfg,
        # --- New in Subtask 6 ---
        # The effective gate-policy mode (none | static | linucb) and the
        # policy's own status() snapshot (bandit update counts for
        # linucb, the static config for static, just the mode for none).
        "policy_mode": mode,
        "policy_status": status,
    }


@app.post("/core/config/update")
async def update_config(request: Request):
    """Update configuration and API keys"""
    try:
        data = await request.json()
        logger.info(f"Received config update request: {data}")
        
        name = data.get("name")
        provider = data.get("provider")
        api_key = data.get("api_key")
        
        if not all([provider, api_key]):
            raise ValueError("Missing required fields: provider, api_key")
        
        # Update API keys section if api_key is provided
        if api_key:
            if "api_keys" not in config.config:
                config.config["api_keys"] = {}
                
            if provider not in config.config["api_keys"]:
                raise ValueError(f"Provider {provider} is not supported")
            
            config.config["api_keys"][provider] = api_key # Use backend name as the key
            
            
        else:
            raise ValueError("Missing required fields: api_key")
        
        config.save_config()
        
        # Try to reinitialize LLM component
        try:
            await refresh_configuration()
            return {"status": "success", "message": "Configuration updated and services restarted"}
        except Exception as e:
            # If restart fails, roll back the configuration
            config.refresh()  # Reload the original configuration
            raise Exception(f"Failed to restart services with new configuration: {str(e)}")
        
    except Exception as e:
        logger.error(f"Config update failed: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update configuration: {str(e)}"
        )

# Add a main function to run the app directly
if __name__ == "__main__":
    # Get server config from config.yaml
    server_config = config.get_server_config()
    host = server_config.get("host", "0.0.0.0")
    port = server_config.get("port", 8000)
    
    # print(f"Starting AIOS server on {host}:{port}")
    # log_config=None prevents uvicorn from applying its own logging
    # dictConfig on startup, which would otherwise reset the root
    # logger's handlers and detach the kernel-log FileHandler wired
    # above -- so post-startup, per-request logs (e.g. report_reward)
    # would never reach kernel.log. With it disabled, uvicorn's logs
    # propagate through the root handlers we configured.
    uvicorn.run(app, host=host, port=port, log_config=None)