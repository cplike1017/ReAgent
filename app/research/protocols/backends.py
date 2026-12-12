"""Static, scalar-only SB3 2.7.0 subset; never imports or executes a backend.

Source contracts and deliberate local restrictions: docs/research-backends.md.
"""

_SB3 = ("stable_baselines3", "2.7.0")
_PPO_DEFAULTS = {"n_steps": 2048, "batch_size": 64, "normalize_advantage": True}


def effective_parameters(draft, overrides=None):
    """Resolve the adapter's pinned defaults without changing the saved draft."""
    backend = draft.backend
    pinned = backend is not None and (backend.name, backend.version) == _SB3
    defaults = _PPO_DEFAULTS if pinned and draft.algorithm.name == "PPO" else {}
    return defaults | draft.algorithm.hyperparameters | (overrides or {})


def check_backend(draft, issue):
    backend = draft.backend
    if backend is None:
        issue("backend_unchecked", "backend", "未声明后端；仅检查通用协议一致性。", "warning")
        return "not_requested"
    algorithm = draft.algorithm.name
    if (backend.name, backend.version) != _SB3 or algorithm not in {"PPO", "DQN"}:
        issue("unsupported_backend", "backend", "目前只静态检查 stable_baselines3 2.7.0 的 PPO/DQN 参数子集。")
        return "unsupported"
    if backend.n_envs is None:
        issue("backend_missing_n_envs", "backend.n_envs", "请明确并行环境数；不能从运行并发数推断。")
    if draft.training.step_unit != "individual_env_transition":
        issue("backend_step_unit", "training.step_unit", "此适配器要求按单个环境 transition 声明 SB3 训练预算。")
    supported = {"discrete"} if algorithm == "DQN" else {"discrete", "continuous", "multi_discrete", "multi_binary"}
    if draft.environment.action_space and draft.environment.action_space not in supported:
        issue("backend_action_space", "environment.action_space", "动作空间不受指定后端算法支持。")

    # These are protocol restrictions on scalar configuration, not an exhaustive
    # implementation of the constructor. Schedules, classes and policy kwargs
    # require an adapter extension; unknown parameters cannot silently pass.
    common = {"learning_rate": "positive", "batch_size": "positive_int", "gamma": "unit"}
    rules = common | ({"n_steps": "positive_int", "n_epochs": "positive_int", "gae_lambda": "unit",
                       "clip_range": "positive", "clip_range_vf": "optional_positive",
                       "normalize_advantage": "bool", "target_kl": "optional_positive"}
                      if algorithm == "PPO" else
                      {"buffer_size": "positive_int", "learning_starts": "nonnegative_int",
                       "train_freq": "positive_int", "gradient_steps": "gradient_steps",
                       "target_update_interval": "positive_int", "tau": "unit",
                       "exploration_fraction": "unit", "exploration_initial_eps": "unit",
                       "exploration_final_eps": "unit"})

    def valid(value, rule):
        if rule == "bool":
            return type(value) is bool
        if rule.endswith("int") or rule == "gradient_steps":
            minimum = -1 if rule == "gradient_steps" else 0 if rule == "nonnegative_int" else 1
            return type(value) is int and minimum <= value <= 2**53 - 1
        if rule == "optional_positive" and value is None:
            return True
        if type(value) not in {int, float}:
            return False
        return 0 <= value <= 1 if rule == "unit" else value > 0

    def parameters(values, path):
        invalid = set()
        for key, value in sorted(values.items()):
            if key not in rules:
                issue("backend_parameter_unsupported", f"{path}.{key}", "此参数不在当前静态适配器范围内；需扩展校验后再使用。")
                invalid.add(key)
            elif not valid(value, rules[key]):
                issue("backend_parameter", f"{path}.{key}", f"参数不满足当前协议约束：{rules[key]}；不接受类型强制转换。")
                invalid.add(key)
        return invalid

    if draft.conditions:
        parameters(draft.algorithm.hyperparameters, "algorithm.hyperparameters")
    effective = [(f"conditions.{index}.parameters", effective_parameters(draft, condition.parameters))
                 for index, condition in enumerate(draft.conditions)]
    if not effective:
        effective = [("algorithm.hyperparameters", effective_parameters(draft))]
    for path, values in effective:
        invalid = parameters(values, path)
        if algorithm != "PPO" or invalid & {"n_steps", "batch_size", "normalize_advantage"}:
            continue
        n_steps, batch = values["n_steps"], values["batch_size"]
        normalize = values["normalize_advantage"]
        buffer_size = n_steps * backend.n_envs if backend.n_envs else None
        if normalize and (batch <= 1 or buffer_size == 1):
            issue("ppo_normalization", path, "启用优势归一化时，batch_size 和 n_steps × n_envs 均必须大于 1。")
        if buffer_size and buffer_size % batch:
            issue("ppo_truncated_minibatch", path, "rollout 大小不能被 batch_size 整除；SB3 会产生尾部 minibatch。", "warning")
        if buffer_size and draft.training.total_steps and draft.training.total_steps % buffer_size:
            issue("ppo_budget_rounding", "training.total_steps", "PPO 按完整 rollout 采样，实际步数可能超过声明预算；比较时需记录实际 transition 数。", "warning")
    return "checked_subset"
