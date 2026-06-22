<template>
	<view class="page">
		<view class="hero-card">
			<view class="hero-title">AI 智能助手</view>
			<view class="hero-desc">NLU 语义理解 → 意图识别 → 智能路由</view>
			<view class="hero-tags">
				<text class="hero-tag tag-reg">挂号</text>
				<text class="hero-tag tag-query">查科室/医生</text>
				<text class="hero-tag tag-consult">医学咨询</text>
				<text class="hero-tag tag-react">ReAct 推理</text>
				<text class="hero-tag tag-report">化验单识别</text>
			</view>
			<view class="hero-detail">支持 NLU 意图解析 + Worker 流水线挂号（科室匹配→诊室→日期→医生→号源→确认），也支持 ReAct 自主推理模式进行症状鉴别诊断（含 15 种症状 × 50+ 疾病映射），点击 📷 可上传检验报告单图片进行智能分析。</view>
		</view>

		<scroll-view class="message-list" scroll-y :scroll-into-view="scrollAnchor">
			<view v-for="(item,index) in messages" :key="index" :id="`msg-${index}`" :class="item.role === 'user' ? 'message-row user' : 'message-row assistant'">
				<view class="bubble">
					<text class="bubble-text">{{ item.content }}</text>
				</view>
			</view>

			<view v-if="agent.errorMessage" class="section-card error-card">
				<view class="section-title">当前状态</view>
				<view class="error-head">
					<text class="error-text">{{ agent.errorMessage }}</text>
					<text class="error-badge" v-if="agent.retryable">可重试</text>
				</view>
			</view>

			<view v-if="agent.steps && agent.steps.length > 0" class="section-card">
				<view class="section-title">当前步骤</view>
				<view class="step-list">
					<view class="step-item" v-for="step in agent.steps" :key="step.key">
						<text class="step-label">{{ step.label }}</text>
						<text :class="step.status === 'completed' ? 'step-status success' : step.status === 'in_progress' ? 'step-status active' : 'step-status'">{{ formatStepStatus(step.status) }}</text>
					</view>
				</view>
			</view>

			<view v-if="agent.agentFlows && agent.agentFlows.length > 0" class="section-card">
				<view class="section-title">Agent 执行流程</view>
				<view class="step-list">
					<view class="flow-item" v-for="flow in agent.agentFlows" :key="flow.key">
						<view class="flow-head">
							<text class="step-label">{{ flow.title }}</text>
							<text :class="flow.status === 'completed' ? 'step-status success' : flow.status === 'failed' ? 'step-status failed' : flow.status === 'waiting' ? 'step-status waiting' : 'step-status active'">{{ formatFlowStatus(flow.status) }}</text>
						</view>
						<text class="flow-summary">{{ flow.summary }}</text>
						<text class="flow-meta" v-if="flow.toolCount">调用工具 {{ flow.toolCount }} 次</text>
					</view>
				</view>
			</view>

			<view v-if="agent.cards && agent.cards.length > 0" class="section-card">
				<view class="section-title">可执行项</view>
				<view class="card-list">
					<view class="action-card" v-for="(card,index) in agent.cards" :key="index" @tap="handleCard(card)">
						<view class="card-head">
							<text class="card-title">{{ card.title }}</text>
							<text class="card-badge" v-if="card.badge">{{ card.badge }}</text>
						</view>
						<text class="card-desc">{{ card.description }}</text>
					</view>
				</view>
			</view>

			<view v-if="agent.toolLogs && agent.toolLogs.length > 0" class="section-card slim">
				<view class="section-title">工具执行</view>
				<view class="tool-log" v-for="(log,index) in agent.toolLogs" :key="index">
					<text class="tool-name">{{ log.name }}</text>
					<text class="tool-summary">{{ log.summary }}</text>
				</view>
			</view>
			<view :id="scrollAnchor"></view>
		</scroll-view>

<!-- 		<view class="quick-actions">
			<view class="quick-btn" @tap="sendAction('welcome')">首页</view>
			<view class="quick-btn" @tap="sendAction('start_registration')">开始挂号</view>
			<view class="quick-btn" @tap="sendAction('view_user_card')">就诊卡</view>
			<view class="quick-btn" @tap="sendAction('view_messages')">消息</view>
			<view class="quick-btn" @tap="sendAction('view_registrations')">我的挂号</view>
			<view class="quick-btn" @tap="sendAction('explain_recommendation')">推荐解释</view>
		</view> -->

		<view class="composer">
			<button class="composer-upload-btn" @tap="chooseReportImage" :disabled="reportAnalyzing">{{ reportAnalyzing ? '识别中…' : '📷' }}</button>
			<input class="composer-input" v-model="inputText" confirm-type="send" placeholder="例如：帮我挂明天内科的号" @confirm="submitText" />
			<button class="composer-btn" @tap="submitText">发送</button>
		</view>
	</view>
</template>

<script>
export default {
	data() {
		return {
			sessionId: '',
			inputText: '',
			messages: [],
			agent: {
				cards: [],
				toolLogs: [],
				steps: [],
				agentFlows: [],
				confirmation: null,
				state: 'idle',
				errorCode: '',
				retryable: null,
				errorMessage: ''
			},
			streamTimer: null,
			reportAnalyzing: false,
			submitting: false,
			scrollAnchor: 'anchor-bottom'
		};
	},
	onLoad() {
		this.sessionId = `${Date.now()}`;
		this.sendAction('welcome');
	},
	beforeDestroy() {
		this.clearStreamTimer();
	},
	methods: {
		formatStepStatus(status) {
			if (status === 'completed') return '已完成';
			if (status === 'in_progress') return '进行中';
			return '待处理';
		},
		formatFlowStatus(status) {
			if (status === 'completed') return '已完成';
			if (status === 'failed') return '执行失败';
			if (status === 'waiting') return '等待补充';
			return '进行中';
		},
		appendUserMessage(text) {
			if (!text) return;
			this.messages.push({ role: 'user', content: text });
		},
		appendAssistantMessageStreaming(text) {
			if (!text) return;
			this.clearStreamTimer();
			let message = { role: 'assistant', content: '' };
			this.messages.push(message);
			let index = this.messages.length - 1;
			let chars = Array.from(text);
			let cursor = 0;
			this.scrollToBottom();
			this.streamTimer = setInterval(() => {
				if (cursor >= chars.length) {
					this.clearStreamTimer();
					return;
				}
				this.messages[index].content += chars[cursor];
				cursor += 1;
				this.scrollToBottom();
			}, 25);
		},
		clearStreamTimer() {
			if (this.streamTimer) {
				clearInterval(this.streamTimer);
				this.streamTimer = null;
			}
		},
		scrollToBottom() {
			this.$nextTick(() => {
				this.scrollAnchor = `msg-${this.messages.length - 1}`;
			});
		},
		submitText() {
			if (this.submitting) {
				return;
			}
			let text = (this.inputText || '').trim();
			if (!text) {
				return;
			}
			this.appendUserMessage(text);
			this.inputText = '';
			this.chat({
				message: text,
				currentPage: '/agent/chat/chat'
			});
		},
		sendAction(action, payload) {
			if (this.submitting) {
				return;
			}
			this.chat({
				action: action,
				payload: payload || {},
				currentPage: '/agent/chat/chat'
			});
		},
		handleCard(card) {
			if (!card || !card.action || this.submitting) {
				return;
			}
			if (card.action === 'navigate') {
				let url = card.payload && card.payload.url ? card.payload.url : '';
				if (!url) return;
				if (url.indexOf('/pages/') === 0) {
					uni.switchTab({ url });
				} else {
					uni.navigateTo({ url });
				}
				return;
			}
			if (card.action === 'create_registration') {
				uni.showModal({
					title: '确认挂号',
					content: '是否确认提交本次挂号？',
					success: (resp) => {
						if (!resp.confirm) return;
						this.submitting = true;
						this.chat({
							action: card.action,
							payload: {
								...(card.payload || {}),
								confirmed: true
							},
							currentPage: '/agent/chat/chat'
						});
					}
				});
				return;
			}
			this.chat({
				action: card.action,
				payload: card.payload || {},
				currentPage: '/agent/chat/chat'
			});
		},
		chooseReportImage() {
				if (this.reportAnalyzing) return;
				uni.chooseImage({
					count: 1,
					sizeType: ['compressed'],
					sourceType: ['album', 'camera'],
					success: (res) => {
						let tempPath = res.tempFilePaths[0];
						uni.compressImage({
							src: tempPath,
							quality: 80,
							success: (compressRes) => {
								this.imageToBase64(compressRes.tempFilePath, (base64) => {
									this.analyzeReport(base64);
								});
							},
							fail: () => {
								this.imageToBase64(tempPath, (base64) => {
									this.analyzeReport(base64);
								});
							}
						});
					}
				});
			},
			imageToBase64(path, callback) {
				uni.getFileSystemManager().readFile({
					filePath: path,
					encoding: 'base64',
					success: (res) => {
						callback(res.data);
					},
					fail: () => {
						uni.showToast({ title: '图片读取失败', icon: 'none' });
					}
				});
			},
			analyzeReport(base64) {
				this.reportAnalyzing = true;
				this.messages.push({ role: 'user', content: '[上传了检验报告单图片]' });
				this.scrollToBottom();
				this.ajax(
					this.api.agentReportAnalyze,
					'POST',
					{ image: base64 },
					(resp) => {
						this.reportAnalyzing = false;
						let result = resp.data.result || {};
						let text = result.interpretation || '报告分析未能生成结果';
						this.appendAssistantMessageStreaming(text);
					},
					false,
					() => {
						this.reportAnalyzing = false;
						uni.showToast({ title: '分析失败，请重试', icon: 'none' });
					}
				);
			},
			chat(data) {
			let request = {
				sessionId: this.sessionId,
				...data
			};
			this.ajax(
				this.api.agentChat,
				'POST',
				request,
				(resp) => {
					let result = resp.data.result || {};
					this.sessionId = result.sessionId || this.sessionId;
					this.agent = {
						cards: result.cards || [],
						toolLogs: result.toolLogs || [],
						steps: result.steps || [],
						agentFlows: result.agentFlows || [],
						confirmation: result.confirmation || null,
						state: result.state || 'idle',
						errorCode: result.errorCode || '',
						retryable: typeof result.retryable === 'boolean' ? result.retryable : null,
						errorMessage: result.errorMessage || ''
					};
					this.submitting = false;
					this.appendAssistantMessageStreaming(result.reply || '助手暂时没有返回内容。');
				},
				false,
				() => {
					this.submitting = false;
				}
			);
		}
	}
};
</script>

<style lang="less">
.page {
	display: flex;
	flex-direction: column;
	height: 100vh;
	background: #f5f7fb;
	padding: 24rpx;
	padding-bottom: 0;
	box-sizing: border-box;
}
.hero-card,
.section-card {
	background: #fff;
	border-radius: 20rpx;
	padding: 24rpx;
	margin-bottom: 20rpx;
	box-shadow: 0 8rpx 24rpx rgba(18, 150, 219, 0.08);
}
.hero-title {
	font-size: 34rpx;
	font-weight: 700;
	color: #222;
}
.hero-desc {
	margin-top: 10rpx;
	font-size: 24rpx;
	color: #666;
	line-height: 1.6;
}
.hero-tags {
	display: flex;
	flex-wrap: wrap;
	gap: 12rpx;
	margin-top: 16rpx;
}
.hero-tag {
	font-size: 22rpx;
	padding: 6rpx 16rpx;
	border-radius: 20rpx;
	line-height: 1.4;
}
.tag-reg { background: #e8f5e9; color: #2e7d32; }
.tag-query { background: #e3f2fd; color: #1565c0; }
.tag-consult { background: #fff3e0; color: #e65100; }
.tag-react { background: #f3e5f5; color: #7b1fa2; }
.tag-report { background: #fce4ec; color: #c62828; }
.hero-detail {
	margin-top: 14rpx;
	font-size: 22rpx;
	color: #999;
	line-height: 1.7;
}
.message-list {
	flex: 1;
	overflow-y: auto;
}
.message-row {
	display: flex;
	margin-bottom: 18rpx;
}
.message-row.user {
	justify-content: flex-end;
}
.message-row.assistant {
	justify-content: flex-start;
}
.bubble {
	max-width: 80%;
	padding: 20rpx 24rpx;
	border-radius: 18rpx;
	background: #ffffff;
}
.message-row.user .bubble {
	background: #1296db;
}
.bubble-text {
	font-size: 26rpx;
	line-height: 1.6;
	color: #333;
}
.message-row.user .bubble-text {
	color: #fff;
}
.section-title {
	font-size: 28rpx;
	font-weight: 600;
	color: #222;
	margin-bottom: 18rpx;
}
.error-card {
	border: 1rpx solid #ffd7d7;
	background: #fff7f7;
}
.error-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 16rpx;
}
.error-text {
	flex: 1;
	font-size: 24rpx;
	line-height: 1.6;
	color: #c62828;
}
.error-badge {
	font-size: 22rpx;
	color: #ed6c02;
	background: rgba(237, 108, 2, 0.12);
	padding: 6rpx 12rpx;
	border-radius: 999rpx;
}
.card-list {
	display: flex;
	flex-direction: column;
	gap: 16rpx;
}
.action-card {
	padding: 20rpx;
	border-radius: 16rpx;
	background: #f7fbff;
	border: 1rpx solid #dceefe;
}
.card-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	margin-bottom: 10rpx;
}
.card-title {
	font-size: 28rpx;
	font-weight: 600;
	color: #222;
}
.card-badge {
	font-size: 22rpx;
	color: #1296db;
	background: rgba(18, 150, 219, 0.12);
	padding: 6rpx 12rpx;
	border-radius: 999rpx;
}
.card-desc {
	font-size: 24rpx;
	color: #666;
	line-height: 1.5;
}
.step-list {
	display: flex;
	flex-direction: column;
	gap: 12rpx;
}
.step-item,
.tool-log {
	display: flex;
	justify-content: space-between;
	gap: 20rpx;
}
.flow-item {
	padding: 18rpx 20rpx;
	border-radius: 16rpx;
	background: #f7fbff;
	border: 1rpx solid #dceefe;
}
.flow-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 20rpx;
}
.flow-summary {
	display: block;
	margin-top: 10rpx;
	font-size: 24rpx;
	line-height: 1.6;
	color: #555;
}
.flow-meta {
	display: block;
	margin-top: 8rpx;
	font-size: 22rpx;
	color: #999;
}
.step-label,
.tool-name {
	font-size: 24rpx;
	color: #333;
}
.step-status,
.tool-summary {
	font-size: 22rpx;
	color: #999;
}
.step-status.success {
	color: #2e7d32;
}
.step-status.active {
	color: #1296db;
}
.step-status.failed {
	color: #d32f2f;
}
.step-status.waiting {
	color: #ed6c02;
}
// .quick-actions {
// 	display: grid;
// 	grid-template-columns: repeat(3, 1fr);
// 	gap: 16rpx;
// 	margin: 20rpx 0;
// }
.quick-btn {
	background: #fff;
	border-radius: 16rpx;
	text-align: center;
	padding: 18rpx 8rpx;
	font-size: 24rpx;
	color: #1296db;
	box-shadow: 0 6rpx 16rpx rgba(18, 150, 219, 0.08);
}
.composer {
	display: flex;
	gap: 16rpx;
	align-items: center;
	padding: 20rpx 0;
	padding-bottom: calc(20rpx + env(safe-area-inset-bottom));
	flex-shrink: 0;
}
.composer-input {
	flex: 1;
	background: #fff;
	border-radius: 16rpx;
	padding: 22rpx 24rpx;
	font-size: 26rpx;
}
.composer-btn {
	width: 150rpx;
	border-radius: 16rpx;
	background: linear-gradient(135deg, #1296db, #47c2ff);
	color: #fff;
	font-size: 26rpx;
	border: none;
}
.composer-upload-btn {
	width: 72rpx;
	height: 72rpx;
	border-radius: 16rpx;
	background: #fff;
	color: #1296db;
	font-size: 32rpx;
	border: 1rpx solid #dceefe;
	line-height: 72rpx;
	padding: 0;
	display: flex;
	align-items: center;
	justify-content: center;
	}
.composer-upload-btn[disabled] {
	opacity: 0.6;
	}
.slim {
	padding-top: 20rpx;
	padding-bottom: 20rpx;
}
</style>
