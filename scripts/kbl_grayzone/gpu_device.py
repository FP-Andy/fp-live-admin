"""Execution device for GPU job code: T4 CUDA, laptop CoreML/DirectML, or CPU.

The worker never silently changes device. The requested ONNX provider must be
in the session and must have executed at least one node (profiling audit);
otherwise the job fails closed, exactly like the former CUDA-only audit.
"""
import collections,json,os,platform
from pathlib import Path

DEVICES=('cuda','coreml','directml','cpu')
PROVIDER={'cuda':'CUDAExecutionProvider','coreml':'CoreMLExecutionProvider',
          'directml':'DmlExecutionProvider','cpu':'CPUExecutionProvider'}
LABEL={'cuda':'T4-CUDA','coreml':'Mac-CoreML','directml':'Windows-DirectML','cpu':'CPU'}

def current(default='cuda'):
    """Device requested by the job runner (T4 runner leaves it unset → CUDA)."""
    value=os.environ.get('KBL_GPU_DEVICE',default)
    if value not in DEVICES:raise ValueError(f'지원하지 않는 실행 장치입니다: {value}')
    return value

def providers(device,device_id=0,cache_dir=None):
    if device=='cuda':return [('CUDAExecutionProvider',{'device_id':device_id,'use_tf32':0}),'CPUExecutionProvider']
    if device=='coreml':
        # Measured 12-09 on M4: MLProgram + CPUAndGPU matches CPU boxes within
        # 0.2px; NeuralEngine was slower and less exact. FP32 accumulation kept.
        options={'ModelFormat':'MLProgram','MLComputeUnits':'CPUAndGPU','AllowLowPrecisionAccumulationOnGPU':'0'}
        cache=cache_dir or os.environ.get('KBL_COREML_CACHE')
        if cache:
            Path(cache).mkdir(parents=True,exist_ok=True);options['ModelCacheDirectory']=str(cache)
        return [('CoreMLExecutionProvider',options),'CPUExecutionProvider']
    if device=='directml':return [('DmlExecutionProvider',{'device_id':device_id}),'CPUExecutionProvider']
    if device=='cpu':return ['CPUExecutionProvider']
    raise ValueError(f'지원하지 않는 실행 장치입니다: {device}')

def session_options(ort,device,threads,profile_prefix=None):
    options=ort.SessionOptions()
    options.intra_op_num_threads=threads;options.inter_op_num_threads=1
    if device=='directml':
        # DirectML requires these two settings (onnxruntime documentation).
        options.enable_mem_pattern=False
        options.execution_mode=ort.ExecutionMode.ORT_SEQUENTIAL
    if profile_prefix:
        Path(profile_prefix).parent.mkdir(parents=True,exist_ok=True)
        options.enable_profiling=True;options.profile_file_prefix=str(profile_prefix)
    return options

def require_available(ort,device):
    available=ort.get_available_providers()
    if PROVIDER[device] not in available:raise RuntimeError(f'{device} 실행 장치를 쓸 수 없습니다: {available}')

def create_session(ort,model,device,threads,device_id=0,profile_prefix=None):
    """Open an ONNX session on exactly the requested device; no CPU substitution."""
    require_available(ort,device)
    session=ort.InferenceSession(str(model),sess_options=session_options(ort,device,threads,profile_prefix),
                                 providers=providers(device,device_id))
    if PROVIDER[device] not in session.get_providers():raise RuntimeError(f'{device} 세션 초기화가 CPU 로 대체됐습니다.')
    session.disable_fallback()
    return session

def kernel_counts(session):
    path=session.end_profiling()
    if not path:return collections.Counter()
    events=json.loads(Path(path).read_text())
    return collections.Counter(e.get('args',{}).get('provider') for e in events if e.get('cat')=='Node')

def check_kernels(counts,device,what='검출'):
    """The requested accelerator must have executed real nodes."""
    if device!='cpu' and not counts.get(PROVIDER[device]):
        raise RuntimeError(f'{what} {PROVIDER[device]} 커널 실행을 확인할 수 없습니다.')

def torch_device(device):
    """Role head (torch) device. CoreML laptops use Apple MPS when present."""
    import torch
    if device=='cuda':
        if not torch.cuda.is_available():raise RuntimeError('CUDA 사용 불가')
        return 'cuda'
    if device=='coreml':
        if os.environ.get('KBL_ROLE_DEVICE','mps')=='mps' and torch.backends.mps.is_available():return 'mps'
        return 'cpu'
    if device=='directml':
        # torch-directml is not part of the pinned laptop runtime; CPU is exact.
        return 'cpu'
    return 'cpu'

def describe(device):
    """Runtime fingerprint recorded with every result (report evidence)."""
    import onnxruntime as ort
    row={'device':device,'label':LABEL[device],'provider':PROVIDER[device],'ortVersion':ort.__version__,
         'platform':platform.platform(),'machine':platform.machine(),'python':platform.python_version()}
    try:
        import torch
        row['torchVersion']=torch.__version__
        if device=='cuda' and torch.cuda.is_available():row['gpuName']=torch.cuda.get_device_name(0)
    except ImportError:pass
    if os.environ.get('KBL_AGENT_RUNTIME_SHA256'):row['runtimeSha256']=os.environ['KBL_AGENT_RUNTIME_SHA256']
    if os.environ.get('KBL_AGENT_HOST'):row['host']=os.environ['KBL_AGENT_HOST'][:80]
    return row
