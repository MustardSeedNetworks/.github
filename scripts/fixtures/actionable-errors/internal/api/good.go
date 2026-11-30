package api

import "net/http"

type handlerFunc func(w http.ResponseWriter, r *http.Request) error

type options struct {
	cfg struct{ Name string }
	fn  func(int) error
}

func (s *Server) logged(w http.ResponseWriter, r *http.Request) {
	if err := s.do(); err != nil {
		slog.Error("do failed", "err", err)
		http.Error(w, "boom", http.StatusInternalServerError)
		return
	}
}

func (s *Server) loggerField(w http.ResponseWriter, r *http.Request) {
	s.logger.Warn("upstream slow", "id", r.Header.Get("X-Request-Id"))
	writeJSON(w, http.StatusBadGateway, nil)
}

func (s *Server) viaApierr(w http.ResponseWriter, r *http.Request) {
	apierr.Write(w, r, err)
	w.WriteHeader(http.StatusServiceUnavailable)
}

func (s *Server) stdlog(w http.ResponseWriter, r *http.Request) {
	log.Printf("failed: %v", err)
	respondError(w, 500, "x")
}

func (s *Server) comparisons(resp *http.Response) bool {
	switch resp.StatusCode {
	case http.StatusInternalServerError:
		return true
	}
	return resp.StatusCode == http.StatusBadGateway
}

func (s *Server) clientErrors(w http.ResponseWriter, r *http.Request) {
	http.Error(w, "nope", http.StatusBadRequest)
	writeJSON(w, http.StatusNotFound, nil)
	respondError(w, 404, "missing 500 in a string")
}

func (s *Server) errorMethodIsNotALogger(w http.ResponseWriter, r *http.Request) {
	logged := true
	_ = logged
	_ = err.Error()
}

func (s *Server) literalLogger(w http.ResponseWriter, r *http.Request) {
	go func() {
		slog.Warn("background retry", "err", err)
		http.Error(w, "x", http.StatusServiceUnavailable)
	}()
}
