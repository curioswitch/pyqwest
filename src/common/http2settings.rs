use pyo3::exceptions::PyValueError;
use pyo3::{pyclass, pymethods, PyResult};

/// The default stream flow control window.
const DEFAULT_STREAM_WINDOW_SIZE: u32 = 4 << 20;

/// The default connection flow control window.
const DEFAULT_CONNECTION_WINDOW_SIZE: u32 = 1 << 30;

/// The largest flow control window HTTP/2 allows.
const MAX_WINDOW_SIZE: u32 = (1 << 31) - 1;

/// Settings for HTTP/2 connections.
#[pyclass(module = "pyqwest", name = "HTTP2Settings", frozen)]
pub(crate) struct Http2Settings {
    #[pyo3(get)]
    stream_window_size: u32,
    #[pyo3(get)]
    connection_window_size: u32,
}

#[pymethods]
impl Http2Settings {
    #[new]
    #[pyo3(signature = (
        *,
        stream_window_size = i64::from(DEFAULT_STREAM_WINDOW_SIZE),
        connection_window_size = i64::from(DEFAULT_CONNECTION_WINDOW_SIZE),
    ))]
    fn py_new(stream_window_size: i64, connection_window_size: i64) -> PyResult<Self> {
        Ok(Self {
            stream_window_size: validate_window_size("stream_window_size", stream_window_size)?,
            connection_window_size: validate_window_size(
                "connection_window_size",
                connection_window_size,
            )?,
        })
    }

    fn __repr__(&self) -> String {
        format!(
            "HTTP2Settings(stream_window_size={}, connection_window_size={})",
            self.stream_window_size, self.connection_window_size
        )
    }
}

impl Default for Http2Settings {
    fn default() -> Self {
        Self {
            stream_window_size: DEFAULT_STREAM_WINDOW_SIZE,
            connection_window_size: DEFAULT_CONNECTION_WINDOW_SIZE,
        }
    }
}

impl Http2Settings {
    pub(crate) fn apply(&self, builder: reqwest::ClientBuilder) -> reqwest::ClientBuilder {
        builder
            .http2_initial_stream_window_size(self.stream_window_size)
            .http2_initial_connection_window_size(self.connection_window_size)
    }
}

fn validate_window_size(name: &str, size: i64) -> PyResult<u32> {
    u32::try_from(size)
        .ok()
        .filter(|size| (1..=MAX_WINDOW_SIZE).contains(size))
        .ok_or_else(|| {
            PyValueError::new_err(format!("{name} must be between 1 and {MAX_WINDOW_SIZE}"))
        })
}
