# -*- mode: python ; coding: utf-8 -*-
block_cipher = None

a = Analysis(
    ['main.py'],
    pathex=['C:\\MultiPair_AI_Trading_Platform'],
    binaries=[],
    datas=[
        ('config', 'config'),
        ('reports', 'reports'),
        ('models', 'models'),
    ],
    hiddenimports=[
        'MetaTrader5', 'duckdb', 'sklearn', 'xgboost', 'PySide6', 'yaml', 'core.feature_flags',
        'run_phase2_audit', 'run_phase3_datacenter', 'run_phase4_strategies',
        'run_phase5_ai_engine', 'run_phase6_7_audit',
        'lightgbm', 'hmmlearn', 'hmmlearn.hmm', 'tzdata', 'zoneinfo',
        'execution.terminal_monitor', 'execution.ea_deployer', 'execution.lab_live', 'execution.live_sizer',
        'execution.news_filter', 'ai_engine.ea_analyzer', 'ai_engine.ea_optimizer', 'ai_engine.strategy_lab',
        'research.build_ledger', 'research.ledger_io', 'strategies.engine_60_vectorized', 'research.trade_simulator',
        'execution.engine', 'execution.ea_guard', 'execution.ea_discovery', 'execution.ea_shadow_tester', 'execution.ea_router', 'execution.trade_limit', 'ui.theme', 'execution.ea_tester', 'execution.lab_jobs', 'ui.supervisor'
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='MultiPair_AI_Trading_Platform',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
)