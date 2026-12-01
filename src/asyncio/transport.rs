use std::path::PathBuf;
use std::sync::{Arc, Mutex, PoisonError};

use arc_swap::ArcSwapOption;
use pyo3::exceptions::PyRuntimeError;
use pyo3::sync::PyOnceLock;
use pyo3::{prelude::*, IntoPyObjectExt as _};

use crate::asyncio::awaitable::{EmptyAwaitable, ValueAwaitable};
use crate::asyncio::request::Request;
use crate::asyncio::response::Response;
use crate::asyncio::runtime::{into_awaitable, AsyncLibrary};
use crate::common::http2settings::Http2Settings;
use crate::common::httpversion::HTTPVersion;
use crate::pyerrors;
use crate::shared::constants::Constants;
use crate::shared::exception::without_pending_exception;
use crate::shared::otel::{Instrumentation, Operation};
use crate::shared::request::BodyError;
use crate::shared::transport::{
    get_default_reqwest_client, new_reqwest_client, ClientParams, DEFAULT_MAX_REDIRECTS,
};

#[pyclass(module = "_pyqwest", name = "HTTPTransport", frozen, from_py_object)]
#[derive(Clone)]
pub struct HttpTransport {
    client: Arc<ArcSwapOption<reqwest::Client>>,
    http3: bool,
    close: bool,

    instrumentation: Instrumentation,
    constants: Constants,
}

#[pymethods]
impl HttpTransport {
    #[new]
    #[pyo3(signature = (
        *,
        tls_ca_cert = None,
        tls_include_system_certs = false,
        tls_key = None,
        tls_cert = None,
        http_version = None,
        http2_settings = None,
        proxy = None,
        uds = None,
        timeout = None,
        connect_timeout = 30.0,
        read_timeout = None,
        pool_idle_timeout = 90.0,
        pool_max_idle_per_host = None,
        max_connections_per_address = None,
        tcp_keepalive_interval = 30.0,
        enable_gzip = true,
        enable_brotli = true,
        enable_zstd = true,
        use_system_dns = false,
        dns_overrides = None,
        enable_cookie_store = false,
        enable_dns_load_balancing = false,
        follow_redirects = true,
        max_redirects = DEFAULT_MAX_REDIRECTS,
        enable_otel = true,
        meter_provider = None,
        tracer_provider = None,
    ))]
    pub(crate) fn new(
        py: Python<'_>,
        tls_ca_cert: Option<&[u8]>,
        tls_include_system_certs: bool,
        tls_key: Option<&[u8]>,
        tls_cert: Option<&[u8]>,
        http_version: Option<Bound<'_, HTTPVersion>>,
        http2_settings: Option<Bound<'_, Http2Settings>>,
        proxy: Option<Bound<'_, PyAny>>,
        uds: Option<PathBuf>,
        timeout: Option<f64>,
        connect_timeout: Option<f64>,
        read_timeout: Option<f64>,
        pool_idle_timeout: Option<f64>,
        pool_max_idle_per_host: Option<usize>,
        max_connections_per_address: Option<usize>,
        tcp_keepalive_interval: Option<f64>,
        enable_gzip: bool,
        enable_brotli: bool,
        enable_zstd: bool,
        use_system_dns: bool,
        dns_overrides: Option<Bound<'_, PyAny>>,
        enable_cookie_store: bool,
        enable_dns_load_balancing: bool,
        follow_redirects: bool,
        max_redirects: usize,
        enable_otel: bool,
        meter_provider: Option<Bound<'_, PyAny>>,
        tracer_provider: Option<Bound<'_, PyAny>>,
    ) -> PyResult<Self> {
        let constants = Constants::get(py)?;
        let instrumentation =
            Instrumentation::new(py, enable_otel, meter_provider, tracer_provider, &constants)?;
        let (client, http3) = new_reqwest_client(ClientParams {
            tls_ca_cert,
            tls_include_system_certs,
            tls_key,
            tls_cert,
            http_version,
            http2_settings,
            proxy,
            uds,
            timeout,
            connect_timeout,
            read_timeout,
            pool_idle_timeout,
            pool_max_idle_per_host,
            max_connections_per_address,
            tcp_keepalive_interval,
            enable_gzip,
            enable_brotli,
            enable_zstd,
            use_system_dns,
            dns_overrides,
            enable_cookie_store,
            enable_dns_load_balancing,
            follow_redirects,
            max_redirects,
            pool_metrics: instrumentation.pool_metrics(),
        })?;
        Ok(Self {
            client: Arc::new(ArcSwapOption::from_pointee(client)),
            http3,
            close: true,
            instrumentation,
            constants,
        })
    }

    fn __aenter__(slf: Py<HttpTransport>, py: Python<'_>) -> PyResult<Py<PyAny>> {
        ValueAwaitable {
            value: Some(slf.into_any()),
        }
        .into_py_any(py)
    }

    fn __aexit__(
        &self,
        py: Python<'_>,
        _exc_type: Py<PyAny>,
        _exc_value: Py<PyAny>,
        _traceback: Py<PyAny>,
    ) -> PyResult<Py<PyAny>> {
        self.aclose(py)
    }

    fn execute<'py>(
        &self,
        py: Python<'py>,
        request: &Bound<'py, Request>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.do_stream(py, request.get())
    }

    fn aclose(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        if self.close {
            self.client.store(None);
        }
        EmptyAwaitable.into_py_any(py)
    }
}

impl HttpTransport {
    pub(super) fn do_stream<'py>(
        &self,
        py: Python<'py>,
        request: &Request,
    ) -> PyResult<Bound<'py, PyAny>> {
        let client_guard = self.client.load();
        let Some(client) = client_guard.as_ref() else {
            return Err(PyRuntimeError::new_err(
                "Executing request on already closed transport",
            ));
        };
        let library = AsyncLibrary::current(py, &self.constants)?;
        let body_error = BodyError::default();
        let (mut request_rs, request_iter_task) =
            request.new_reqwest(py, self.http3, library, &body_error)?;
        let mut response =
            Response::pending(py, body_error.clone(), self.constants.clone(), library)?;
        let operation = self.instrumentation.start(py, &request.head)?;
        operation.inject(py, &mut request_rs)?;
        let on_done =
            EndOperationCallback::new(operation.clone(), self.constants.clone(), request_iter_task)
                .into_bound_py_any(py)?;
        into_awaitable(
            py,
            library,
            &self.constants,
            {
                let client = client.clone();
                async move {
                    let res = client.execute(request_rs).await.map_err(|e| {
                        body_error
                            .take()
                            .unwrap_or_else(|| pyerrors::from_reqwest(&e, "Request failed"))
                    })?;
                    operation.fill_response(&res);
                    response.fill(res).await;
                    Ok(response)
                }
            },
            Some(on_done),
        )
    }

    pub(super) fn do_execute<'py>(
        &self,
        py: Python<'py>,
        request: &Request,
    ) -> PyResult<Bound<'py, PyAny>> {
        let client_guard = self.client.load();
        let Some(client) = client_guard.as_ref() else {
            return Err(PyRuntimeError::new_err(
                "Executing request on already closed transport",
            ));
        };
        let library = AsyncLibrary::current(py, &self.constants)?;
        let body_error = BodyError::default();
        let (mut request_rs, request_iter_task) =
            request.new_reqwest(py, self.http3, library, &body_error)?;
        let mut response =
            Response::pending(py, body_error.clone(), self.constants.clone(), library)?;
        let operation = self.instrumentation.start(py, &request.head)?;
        operation.inject(py, &mut request_rs)?;
        let on_done =
            EndOperationCallback::new(operation.clone(), self.constants.clone(), request_iter_task)
                .into_bound_py_any(py)?;
        into_awaitable(
            py,
            library,
            &self.constants,
            {
                let client = client.clone();
                async move {
                    let res = client.execute(request_rs).await.map_err(|e| {
                        body_error
                            .take()
                            .unwrap_or_else(|| pyerrors::from_reqwest(&e, "Request failed"))
                    })?;
                    operation.fill_response(&res);
                    response.fill(res).await;
                    let full_response = response.into_full_response().await?;
                    Ok(full_response)
                }
            },
            Some(on_done),
        )
    }

    pub(super) fn py_default(py: Python<'_>) -> PyResult<Self> {
        let constants = Constants::get(py)?;
        let instrumentation = Instrumentation::new(py, true, None, None, &constants)?;
        Ok(Self {
            client: Arc::new(ArcSwapOption::from_pointee(get_default_reqwest_client(
                py,
                instrumentation.pool_metrics(),
            ))),
            http3: false,
            close: false,
            instrumentation,
            constants,
        })
    }
}

static DEFAULT_TRANSPORT: PyOnceLock<Py<HttpTransport>> = PyOnceLock::new();

#[pyfunction]
pub(crate) fn get_default_transport(py: Python<'_>) -> PyResult<Py<HttpTransport>> {
    Ok(DEFAULT_TRANSPORT
        .get_or_try_init(py, || Py::new(py, HttpTransport::py_default(py)?))?
        .clone_ref(py))
}

#[pyclass(module = "_pyqwest.async", frozen)]
struct EndOperationCallback {
    /// Taken by whichever ends it: the call, or `Drop` if no call came.
    operation: Mutex<Option<Operation>>,
    constants: Constants,
    request_iter_task: Arc<ArcSwapOption<Py<PyAny>>>,
}

impl EndOperationCallback {
    const fn new(
        operation: Operation,
        constants: Constants,
        request_iter_task: Arc<ArcSwapOption<Py<PyAny>>>,
    ) -> Self {
        Self {
            operation: Mutex::new(Some(operation)),
            constants,
            request_iter_task,
        }
    }
}

#[pymethods]
impl EndOperationCallback {
    fn __call__(&self, py: Python<'_>, fut: &Bound<'_, PyAny>) -> PyResult<()> {
        let operation = self
            .operation
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        let res = fut.call_method0(&self.constants.result);
        let mut cancelled = Ok(());
        if let Some(task) = self.request_iter_task.swap(None) {
            let response = res
                .as_ref()
                .ok()
                .and_then(|res| res.cast::<Response>().ok());
            match response {
                // Move the request iterator task to the response being returned in this future
                // so it can be canceled when the response is closed.
                Some(response) => response.get().set_request_iter_task(task),
                None => {
                    // Response already failed, cancel the request iterator here.
                    cancelled = task.call_method0(py, &self.constants.cancel).map(drop);
                }
            }
        }
        // End the operation even if the cancel failed, since Drop no longer can.
        let ended = operation.map_or(Ok(()), |operation| operation.end(py, res.as_ref().err()));
        match (ended, cancelled) {
            (Err(end_err), Err(cancel_err)) => {
                cancel_err.write_unraisable(py, Some(fut));
                Err(end_err)
            }
            (ended, cancelled) => ended.and(cancelled),
        }
    }
}

impl Drop for EndOperationCallback {
    fn drop(&mut self) {
        let operation = self
            .operation
            .get_mut()
            .unwrap_or_else(PoisonError::into_inner);
        let Some(operation) = operation.take() else {
            return;
        };
        // A done callback freed without being called still ends its operation,
        // so the span closes and the active request count comes back down. That
        // happens when the event loop or trio run ends before the request
        // completes, leaving its outcome nowhere to go.
        Python::attach(|py| {
            without_pending_exception(py, || {
                if let Some(task) = self.request_iter_task.swap(None) {
                    let task = task.bind(py);
                    if let Err(e) = task.call_method0(&self.constants.cancel_soon) {
                        e.write_unraisable(py, Some(task));
                    }
                }
                let err = PyRuntimeError::new_err("request ended without completing");
                if let Err(e) = operation.end(py, Some(&err)) {
                    e.write_unraisable(py, None);
                }
            });
        });
    }
}
