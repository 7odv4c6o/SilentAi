# -*- coding: utf-8 -*-
"""Smart Candle Pressure V2 — استراتژی تطبیقی تحلیل داخل کندل زنده.

V2: تحلیل با مدت پویا، ورود لحظه‌ای هوشمند و انقضای چندبازه‌ای اعتبارسنجی‌شده؛
بدون دادهٔ واقعی هیچ احتمال یا درصدی ساخته نمی‌شود.
"""
from .config import SmartCandleConfig
from .strategy import SmartCandlePressure, Decision
from .multi_horizon import MultiHorizonPredictor
from .dynamic_expiry import DynamicExpiryEngine
from .entry_engine import SmartEntryEngine
from .sequential_engine import DynamicAnalysisEngine
from .persistence_analyzer import PressurePersistenceAnalyzer
from .self_learning import SelfLearningStore

__version__ = "2.0.0"
__all__ = ["SmartCandleConfig", "SmartCandlePressure", "Decision",
           "MultiHorizonPredictor", "DynamicExpiryEngine", "SmartEntryEngine",
           "DynamicAnalysisEngine", "PressurePersistenceAnalyzer",
           "SelfLearningStore", "__version__"]
