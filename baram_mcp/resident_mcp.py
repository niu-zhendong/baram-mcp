"""Register numerical requests only, never user-provided commands or paths."""
from .resident import ANGLE_RANGE, MAX_POINTS, SPEED_RANGE


def attach(session,remote):
    def add(key,fn,description,props,write=False):
        session.methods[key]=fn
        session.specs[key]=dict(name=key,description=description,
            inputSchema=dict(type='object',properties=props,required=list(props),additionalProperties=False),
            annotations=dict(readOnlyHint=not write,idempotentHint=not write,
                             destructiveHint=False,openWorldHint=False))
    def vector(lo,hi):
        return dict(type='array',items=dict(type='number',minimum=lo,maximum=hi),
                    minItems=1,maxItems=MAX_POINTS,uniqueItems=True)
    ident=dict(type='string',pattern='^[a-f0-9]{24}$')
    confirm=dict(type='boolean',enum=[True])
    add('resident_status',remote.status,'查看本机常驻端的状态、最近请求和就绪标志。',{})
    add('resident_submit',remote.submit,f'确认后请求本机固定模板的独立工况扫描，最多 {MAX_POINTS} 点。保留返回的请求号。',
        dict(angles=vector(*ANGLE_RANGE),speeds=vector(*SPEED_RANGE),confirm=confirm),True)
    add('resident_result',remote.receipt,'跨会话查看请求的处理阶段和各点结果摘要。',dict(request_id=ident))
    add('resident_cancel',remote.cancel,'仅请求当前工况保存退出并取消余下各点。',dict(request_id=ident,confirm=confirm),True)
    return session
