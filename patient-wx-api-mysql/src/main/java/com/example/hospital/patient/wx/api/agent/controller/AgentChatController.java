package com.example.hospital.patient.wx.api.agent.controller;

import cn.dev33.satoken.stp.StpUtil;
import com.example.hospital.patient.wx.api.agent.config.AgentProperties;
import com.example.hospital.patient.wx.api.agent.dto.AgentChatRequest;
import com.example.hospital.patient.wx.api.agent.dto.AgentChatResponse;
import com.example.hospital.patient.wx.api.agent.multi.config.ReactAgentProperties;
import com.example.hospital.patient.wx.api.agent.service.AgentOrchestratorService;
import com.example.hospital.patient.wx.api.common.R;
import com.example.hospital.patient.wx.api.exception.HospitalException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.annotation.Resource;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.HashMap;
import java.util.Map;

@RestController
@RequestMapping("/agent")
public class AgentChatController {
    private static final Logger log = LoggerFactory.getLogger(AgentChatController.class);

    @Resource
    private AgentProperties agentProperties;

    @Resource
    private AgentOrchestratorService agentOrchestratorService;

    @Resource
    private ReactAgentProperties reactAgentProperties;

    @Resource
    private ObjectMapper objectMapper;

    @PostMapping("/chat")
    public R chat(@RequestBody(required = false) AgentChatRequest request) {
        if (!agentProperties.isEnabled()) {
            throw new HospitalException("Agent 功能未启用");
        }
        Integer userId = StpUtil.isLogin() ? StpUtil.getLoginIdAsInt() : null;
        AgentChatResponse response = agentOrchestratorService.chat(request, userId);
        return R.ok().put("result", response);
    }

    @PostMapping("/report/analyze")
    public R analyzeReport(@RequestBody Map<String, Object> body) {
        String image = body != null && body.get("image") instanceof String
                ? (String) body.get("image") : "";
        if (image.isEmpty()) {
            throw new HospitalException("请上传报告单图片");
        }

        // Build report endpoint from react-agent config (same host, /report/analyze path)
        String reactEndpoint = reactAgentProperties.getEndpoint();
        String reportUrl = reactEndpoint.replace("/react-agent/chat", "/report/analyze");

        try {
            HttpURLConnection conn = (HttpURLConnection) new URL(reportUrl).openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(reactAgentProperties.getTimeoutMillis());
            conn.setReadTimeout(reactAgentProperties.getTimeoutMillis());
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");

            Map<String, String> reqBody = new HashMap<>();
            reqBody.put("image", image);
            byte[] reqBytes = objectMapper.writeValueAsBytes(reqBody);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(reqBytes);
            }

            int status = conn.getResponseCode();
            if (status < 200 || status >= 300) {
                log.warn("Report analysis HTTP status={}", status);
                return R.error("报告分析服务暂不可用");
            }

            @SuppressWarnings("unchecked")
            Map<String, Object> result = objectMapper.readValue(readAll(conn.getInputStream()), Map.class);
            log.info("Report analysis: success={} indicators={} abnormal={}",
                    result.get("success"), result.get("indicators") instanceof java.util.List
                            ? ((java.util.List<?>) result.get("indicators")).size() : 0,
                    result.get("abnormalCount"));
            return R.ok().put("result", result);
        } catch (Exception e) {
            log.warn("Report analysis failed: {}", e.getMessage());
            return R.error("报告分析服务暂不可用，请稍后重试");
        }
    }

    private byte[] readAll(InputStream is) throws Exception {
        try (InputStream in = is; ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[1024];
            int len;
            while ((len = in.read(buf)) != -1) out.write(buf, 0, len);
            return out.toByteArray();
        }
    }
}
