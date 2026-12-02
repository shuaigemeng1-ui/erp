"""跨模块共享契约与只读端口包。

本包严格禁止导入任何 ``app.modules.*``（由 AST DAG 门禁强制检查），
用于消除模块间双向循环依赖并确保单向 DAG 架构。
"""

from __future__ import annotations
