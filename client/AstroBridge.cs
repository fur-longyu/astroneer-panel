using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace AstroBridge
{
    internal sealed class BridgeConfig
    {
        public string Server = "";
        public int Port = 8777;
        public int LocalPort = 8777;
        public string LocalAddress = "127.0.0.1";
        public bool PreferIpv6 = true;
        public bool AutoStart = false;

        public static BridgeConfig Load(string[] args)
        {
            BridgeConfig config = new BridgeConfig();
            string path = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "AstroBridge.cfg");
            if (File.Exists(path))
            {
                foreach (string raw in File.ReadAllLines(path, Encoding.UTF8))
                {
                    string line = raw.Trim();
                    if (line.Length == 0 || line.StartsWith(";") || line.StartsWith("#")) continue;
                    int eq = line.IndexOf('=');
                    if (eq <= 0) continue;
                    string key = line.Substring(0, eq).Trim().ToLowerInvariant();
                    string value = line.Substring(eq + 1).Trim();
                    if (key == "server") config.Server = value;
                    else if (key == "port") ParsePort(value, 8777, out config.Port);
                    else if (key == "local_port") ParsePort(value, 8777, out config.LocalPort);
                    else if (key == "local_address") config.LocalAddress = value;
                    else if (key == "prefer_ipv6") config.PreferIpv6 = ParseBool(value, true);
                }
            }
            for (int i = 0; i < args.Length; i++)
            {
                string arg = args[i].ToLowerInvariant();
                if (arg == "--server" && i + 1 < args.Length) config.Server = args[++i];
                else if (arg == "--port" && i + 1 < args.Length) ParsePort(args[++i], 8777, out config.Port);
                else if (arg == "--local-port" && i + 1 < args.Length) ParsePort(args[++i], 8777, out config.LocalPort);
                else if (arg == "--local-address" && i + 1 < args.Length) config.LocalAddress = args[++i];
                else if (arg == "--autostart") config.AutoStart = true;
                else if (arg == "--no-ipv6") config.PreferIpv6 = false;
            }
            return config;
        }

        private static void ParsePort(string value, int fallback, out int port)
        {
            if (!int.TryParse(value, NumberStyles.Integer, CultureInfo.InvariantCulture, out port)
                || port < 1 || port > 65535)
            {
                port = fallback;
            }
        }

        private static bool ParseBool(string value, bool fallback)
        {
            string v = value.Trim().ToLowerInvariant();
            if (v == "1" || v == "true" || v == "yes" || v == "on") return true;
            if (v == "0" || v == "false" || v == "no" || v == "off") return false;
            return fallback;
        }
    }

    internal sealed class BridgeSession
    {
        public string Key;
        public IPEndPoint Client;
        public Socket Upstream;
        public volatile bool Active = true;
    }

    internal sealed class MainForm : Form
    {
        private static readonly Color ColorBg = Color.FromArgb(7, 12, 23);
        private static readonly Color ColorCard = Color.FromArgb(15, 26, 46);
        private static readonly Color ColorField = Color.FromArgb(9, 17, 31);
        private static readonly Color ColorText = Color.FromArgb(230, 237, 247);
        private static readonly Color ColorMuted = Color.FromArgb(137, 157, 184);
        private static readonly Color ColorAccent = Color.FromArgb(255, 162, 92);
        private static readonly Color ColorCyan = Color.FromArgb(99, 224, 255);
        private static readonly Color ColorGreen = Color.FromArgb(92, 235, 164);

        private readonly BridgeConfig config;
        private readonly object sessionLock = new object();
        private readonly Dictionary<string, BridgeSession> sessions = new Dictionary<string, BridgeSession>();
        private readonly TextBox serverBox = new TextBox();
        private readonly NumericUpDown portBox = new NumericUpDown();
        private readonly NumericUpDown localPortBox = new NumericUpDown();
        private readonly CheckBox ipv6Check = new CheckBox();
        private readonly Label localAddressLabel = new Label();
        private readonly Label statusLabel = new Label();
        private readonly Label countersLabel = new Label();
        private readonly TextBox logBox = new TextBox();
        private readonly Button startButton = new Button();
        private readonly Button stopButton = new Button();
        private readonly Button copyButton = new Button();
        private readonly System.Windows.Forms.Timer uiTimer = new System.Windows.Forms.Timer();

        private Socket listener;
        private Thread acceptThread;
        private volatile bool running;
        private IPAddress remoteAddress;
        private int remotePort;
        private long packetsToServer;
        private long packetsToClient;

        public MainForm(BridgeConfig cfg)
        {
            config = cfg;
            BuildUi();
            ApplyConfigToUi();
            uiTimer.Interval = 500;
            uiTimer.Tick += delegate { RefreshCounters(); };
            Shown += delegate
            {
                Log("AstroBridge 已就绪。确认服务器地址后点击“启动桥接”，或运行联机包内的启动脚本。");
                if (config.AutoStart)
                {
                    BeginInvoke(new Action(StartBridge));
                }
            };
            FormClosing += delegate { StopBridge(false); };
        }

        private void BuildUi()
        {
            Text = "AstroBridge · Astroneer IPv6 联机桥";
            ClientSize = new Size(660, 648);
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = ColorBg;
            ForeColor = ColorText;
            Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular);
            AutoScaleMode = AutoScaleMode.Dpi;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;

            Panel header = new Panel();
            header.Location = new Point(0, 0);
            header.Size = new Size(660, 88);
            header.BackColor = ColorCard;
            header.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            Controls.Add(header);

            Panel accentBar = new Panel();
            accentBar.Location = new Point(0, 0);
            accentBar.Size = new Size(660, 3);
            accentBar.BackColor = ColorAccent;
            header.Controls.Add(accentBar);

            Label title = new Label();
            title.Text = "ASTRO // BRIDGE";
            title.Font = new Font("Microsoft YaHei UI", 18F, FontStyle.Bold);
            title.ForeColor = ColorAccent;
            title.AutoSize = true;
            title.Location = new Point(24, 16);
            header.Controls.Add(title);

            Label subtitle = new Label();
            subtitle.Text = "Astroneer 本地转换客户端  ·  IPv4 → IPv6 UDP 转发";
            subtitle.Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular);
            subtitle.ForeColor = ColorMuted;
            subtitle.AutoSize = true;
            subtitle.Location = new Point(26, 55);
            header.Controls.Add(subtitle);

            Label serverLabel = MakeLabel("服务器 IPv6 域名 / 地址", 28, 108);
            Controls.Add(serverLabel);
            serverBox.Location = new Point(28, 132);
            serverBox.Size = new Size(604, 30);
            StyleTextBox(serverBox);
            serverBox.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            Controls.Add(serverBox);

            Label remoteLabel = MakeLabel("服务器游戏端口", 28, 178);
            Controls.Add(remoteLabel);
            ConfigurePortBox(portBox, 28, 202);
            Controls.Add(portBox);

            Label localLabel = MakeLabel("本地监听端口（需与服务器端口一致）", 330, 178);
            Controls.Add(localLabel);
            ConfigurePortBox(localPortBox, 330, 202);
            Controls.Add(localPortBox);

            ipv6Check.Text = "优先通过 IPv6 转发（推荐；解析不到 AAAA 时回退 IPv4）";
            ipv6Check.ForeColor = ColorText;
            ipv6Check.BackColor = ColorBg;
            ipv6Check.AutoSize = true;
            ipv6Check.Location = new Point(28, 246);
            Controls.Add(ipv6Check);

            localAddressLabel.AutoSize = true;
            localAddressLabel.ForeColor = ColorCyan;
            localAddressLabel.Location = new Point(28, 278);
            localAddressLabel.Font = new Font("Microsoft YaHei UI", 10F, FontStyle.Bold);
            Controls.Add(localAddressLabel);

            startButton.Text = "▶  启动桥接";
            startButton.Location = new Point(28, 310);
            startButton.Size = new Size(176, 42);
            StyleButton(startButton, ColorAccent, Color.FromArgb(32, 22, 10), true);
            startButton.Click += delegate { StartBridge(); };
            Controls.Add(startButton);

            stopButton.Text = "■  停止";
            stopButton.Location = new Point(216, 310);
            stopButton.Size = new Size(112, 42);
            StyleButton(stopButton, Color.FromArgb(25, 39, 64), ColorText, false);
            stopButton.Enabled = false;
            stopButton.Click += delegate { StopBridge(true); };
            Controls.Add(stopButton);

            copyButton.Text = "复制连接地址";
            copyButton.Location = new Point(340, 310);
            copyButton.Size = new Size(142, 42);
            StyleButton(copyButton, Color.FromArgb(25, 39, 64), ColorText, false);
            copyButton.Click += delegate
            {
                try
                {
                    string address = string.IsNullOrWhiteSpace(config.LocalAddress) ? "127.0.0.1" : config.LocalAddress.Trim();
                    Clipboard.SetText(address + ":" + localPortBox.Value.ToString(CultureInfo.InvariantCulture));
                    Log("已复制本地游戏连接地址");
                }
                catch (Exception ex)
                {
                    Log("复制失败：" + ex.Message);
                }
            };
            Controls.Add(copyButton);

            statusLabel.AutoSize = true;
            statusLabel.ForeColor = ColorMuted;
            statusLabel.Location = new Point(28, 366);
            statusLabel.Font = new Font("Microsoft YaHei UI", 10F, FontStyle.Bold);
            statusLabel.Text = "●  未启动";
            Controls.Add(statusLabel);

            countersLabel.AutoSize = true;
            countersLabel.ForeColor = ColorMuted;
            countersLabel.Location = new Point(28, 394);
            countersLabel.Text = "映射 0  ·  发送 0  ·  接收 0";
            Controls.Add(countersLabel);

            Label logLabel = MakeLabel("运行日志", 28, 426);
            Controls.Add(logLabel);
            logBox.Location = new Point(28, 450);
            logBox.Size = new Size(604, 146);
            logBox.Multiline = true;
            logBox.ReadOnly = true;
            logBox.ScrollBars = ScrollBars.Vertical;
            logBox.WordWrap = false;
            logBox.BackColor = Color.FromArgb(4, 9, 18);
            logBox.ForeColor = Color.FromArgb(157, 196, 232);
            logBox.BorderStyle = BorderStyle.FixedSingle;
            logBox.Font = new Font("Consolas", 9F, FontStyle.Regular);
            logBox.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            Controls.Add(logBox);

            Label footer = new Label();
            footer.AutoSize = false;
            footer.Location = new Point(28, 606);
            footer.Size = new Size(604, 32);
            footer.ForeColor = ColorMuted;
            footer.Font = new Font("Microsoft YaHei UI", 8.5F, FontStyle.Regular);
            footer.Text = "每台玩家电脑运行一个即可；服务器宿主机无需运行本工具。\r\n请确保服务器 UDP 端口已在防火墙放行，并保持本窗口开启。";
            Controls.Add(footer);
        }

        private Label MakeLabel(string text, int x, int y)
        {
            Label label = new Label();
            label.Text = text;
            label.AutoSize = true;
            label.ForeColor = ColorMuted;
            label.Location = new Point(x, y);
            return label;
        }

        private void StyleTextBox(TextBox box)
        {
            box.BackColor = ColorField;
            box.ForeColor = ColorText;
            box.BorderStyle = BorderStyle.FixedSingle;
            box.Font = new Font("Consolas", 11F, FontStyle.Regular);
        }

        private void ConfigurePortBox(NumericUpDown box, int x, int y)
        {
            box.Minimum = 1;
            box.Maximum = 65535;
            box.Value = 8777;
            box.Location = new Point(x, y);
            box.Size = new Size(270, 30);
            box.BackColor = ColorField;
            box.ForeColor = ColorText;
            box.BorderStyle = BorderStyle.FixedSingle;
            box.Font = new Font("Consolas", 11F, FontStyle.Regular);
            box.TextAlign = HorizontalAlignment.Left;
            box.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
        }

        private void StyleButton(Button button, Color back, Color fore, bool primary)
        {
            button.FlatStyle = FlatStyle.Flat;
            button.FlatAppearance.BorderSize = 1;
            button.FlatAppearance.BorderColor = primary ? Color.FromArgb(255, 190, 132) : Color.FromArgb(50, 72, 107);
            button.FlatAppearance.MouseOverBackColor = primary ? Color.FromArgb(255, 181, 123) : Color.FromArgb(34, 53, 84);
            button.BackColor = back;
            button.ForeColor = fore;
            button.Font = new Font("Microsoft YaHei UI", 10F, FontStyle.Bold);
            button.Cursor = Cursors.Hand;
        }

        private void ApplyConfigToUi()
        {
            serverBox.Text = config.Server;
            portBox.Value = Math.Max(1, Math.Min(65535, config.Port));
            localPortBox.Value = Math.Max(1, Math.Min(65535, config.LocalPort));
            ipv6Check.Checked = config.PreferIpv6;
            UpdateLocalAddressLabel();
            localPortBox.ValueChanged += delegate { UpdateLocalAddressLabel(); };
        }

        private void UpdateLocalAddressLabel()
        {
            string address = config.LocalAddress;
            if (string.IsNullOrWhiteSpace(address)) address = "127.0.0.1";
            localAddressLabel.Text = "本地游戏连接地址：" + address + ":" +
                ((int)localPortBox.Value).ToString(CultureInfo.InvariantCulture);
        }

        private void Log(string message)
        {
            if (IsDisposed) return;
            if (InvokeRequired)
            {
                try { BeginInvoke(new Action<string>(Log), message); }
                catch { }
                return;
            }
            if (logBox.TextLength > 220000)
            {
                logBox.Text = logBox.Text.Substring(logBox.TextLength - 160000);
            }
            logBox.AppendText("[" + DateTime.Now.ToString("HH:mm:ss") + "] " + message + Environment.NewLine);
            logBox.SelectionStart = logBox.TextLength;
            logBox.ScrollToCaret();
        }

        private void SetStatus(string text, Color color)
        {
            if (IsDisposed) return;
            if (InvokeRequired)
            {
                try { BeginInvoke(new Action<string, Color>(SetStatus), text, color); }
                catch { }
                return;
            }
            statusLabel.Text = "●  " + text;
            statusLabel.ForeColor = color;
        }

        private void SetRunningUi(bool isRunning)
        {
            startButton.Enabled = !isRunning;
            stopButton.Enabled = isRunning;
            serverBox.Enabled = !isRunning;
            portBox.Enabled = !isRunning;
            localPortBox.Enabled = !isRunning;
            ipv6Check.Enabled = !isRunning;
            startButton.Text = isRunning ? "桥接运行中" : "▶  启动桥接";
            if (isRunning) uiTimer.Start();
            else uiTimer.Stop();
        }

        private void StartBridge()
        {
            if (running) return;
            string host = serverBox.Text.Trim();
            if (host.Length == 0)
            {
                MessageBox.Show(this, "请填写服务器的 IPv6 域名或地址。", "AstroBridge",
                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
                serverBox.Focus();
                return;
            }
            if (host.StartsWith("[") && host.EndsWith("]") && host.Length > 2)
            {
                host = host.Substring(1, host.Length - 2);
            }
            int serverPort = (int)portBox.Value;
            int localPort = (int)localPortBox.Value;
            bool preferIpv6 = ipv6Check.Checked;
            IPAddress localAddress;
            string localAddressText = (config.LocalAddress ?? "").Trim();
            if (localAddressText.Length == 0) localAddressText = "127.0.0.1";
            if (!IPAddress.TryParse(localAddressText, out localAddress) ||
                localAddress.AddressFamily != AddressFamily.InterNetwork)
            {
                MessageBox.Show(this,
                    "本机绑定地址必须是 IPv4 地址。\r\n例如服务器公网 IPv4 回环别名（120.230.119.86），普通本机模式为 127.0.0.1。",
                    "AstroBridge 配置错误", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            try
            {
                IPAddress parsed;
                IPAddress[] addresses;
                if (IPAddress.TryParse(host, out parsed))
                {
                    addresses = new IPAddress[] { parsed };
                }
                else
                {
                    addresses = Dns.GetHostAddresses(host);
                }
                if (addresses == null || addresses.Length == 0)
                {
                    throw new InvalidOperationException("域名没有解析到任何地址。");
                }

                bool usedIpv6;
                remoteAddress = PickAddress(addresses, preferIpv6, out usedIpv6);
                remotePort = serverPort;

                Socket socket = new Socket(AddressFamily.InterNetwork, SocketType.Dgram, ProtocolType.Udp);
                socket.ExclusiveAddressUse = true;
                try
                {
                    socket.Bind(new IPEndPoint(localAddress, localPort));
                }
                catch (SocketException)
                {
                    socket.Close();
                    throw new InvalidOperationException(
                        "本地 UDP 地址 " + localAddress + ":" +
                        localPort.ToString(CultureInfo.InvariantCulture) +
                        " 无法绑定或已被占用。\r\n\r\n本机 IPv4 回环别名尚未添加时会失败；请先以管理员身份运行“添加回环别名.bat”。\r\n如果这台电脑就是服务器主机，可直接按回环方案测试。");
                }
                listener = socket;
                running = true;
                acceptThread = new Thread(AcceptLoop);
                acceptThread.IsBackground = true;
                acceptThread.Name = "AstroBridge-UDP";
                acceptThread.Start();

                SetRunningUi(true);
                SetStatus("桥接中  →  " + FormatEndpoint(remoteAddress, serverPort), ColorGreen);
                Log("本地监听 " + localAddress + ":" + localPort.ToString(CultureInfo.InvariantCulture) +
                    (usedIpv6 ? "   →   " : "   (IPv4 回退) →   ") +
                    FormatEndpoint(remoteAddress, serverPort) + "  [" + host + "]");
                if (preferIpv6 && !usedIpv6)
                {
                    Log("警告：域名没有可用的 IPv6 地址，当前回退为 IPv4 转发。");
                }
                Log("现在可以在 Astroneer 中连接服务器；请保持本窗口运行。");
            }
            catch (Exception ex)
            {
                StopBridge(false);
                SetStatus("启动失败", Color.FromArgb(255, 107, 107));
                Log("启动失败：" + ex.Message);
                MessageBox.Show(this, ex.Message, "AstroBridge 无法启动",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private IPAddress PickAddress(IPAddress[] addresses, bool preferIpv6, out bool usedIpv6)
        {
            IPAddress v6Global = null;
            IPAddress v6Any = null;
            IPAddress v4 = null;
            foreach (IPAddress address in addresses)
            {
                if (address.AddressFamily == AddressFamily.InterNetworkV6)
                {
                    if (address.IsIPv6LinkLocal) continue;
                    if (v6Any == null) v6Any = address;
                    if (!address.IsIPv6SiteLocal && !IPAddress.IsLoopback(address)) v6Global = address;
                }
                else if (address.AddressFamily == AddressFamily.InterNetwork)
                {
                    if (v4 == null) v4 = address;
                }
            }
            if (preferIpv6 && (v6Global != null || v6Any != null))
            {
                usedIpv6 = true;
                return v6Global ?? v6Any;
            }
            if (v4 != null)
            {
                usedIpv6 = false;
                return v4;
            }
            if (v6Global != null || v6Any != null)
            {
                usedIpv6 = true;
                return v6Global ?? v6Any;
            }
            throw new InvalidOperationException("无法选择可用的服务器地址。");
        }

        private static string FormatEndpoint(IPAddress address, int port)
        {
            if (address.AddressFamily == AddressFamily.InterNetworkV6)
            {
                return "[" + address.ToString() + "]:" + port.ToString(CultureInfo.InvariantCulture);
            }
            return address.ToString() + ":" + port.ToString(CultureInfo.InvariantCulture);
        }

        private void AcceptLoop()
        {
            byte[] buffer = new byte[65535];
            while (running)
            {
                try
                {
                    EndPoint remoteEndpoint = new IPEndPoint(IPAddress.Any, 0);
                    int received = listener.ReceiveFrom(buffer, ref remoteEndpoint);
                    if (received <= 0) continue;
                    IPEndPoint client = (IPEndPoint)remoteEndpoint;
                    BridgeSession session = GetOrCreateSession(client);
                    if (session == null) continue;
                    session.Upstream.Send(buffer, received, SocketFlags.None);
                    Interlocked.Add(ref packetsToServer, 1);
                }
                catch (ObjectDisposedException)
                {
                    break;
                }
                catch (SocketException ex)
                {
                    if (!running) break;
                    if (ex.SocketErrorCode == SocketError.OperationAborted ||
                        ex.SocketErrorCode == SocketError.Interrupted) break;
                    Log("接收本地数据包失败：" + ex.Message);
                    Thread.Sleep(40);
                }
                catch (Exception ex)
                {
                    if (!running) break;
                    Log("转发线程异常：" + ex.Message);
                    Thread.Sleep(100);
                }
            }
        }

        private BridgeSession GetOrCreateSession(IPEndPoint client)
        {
            string key = client.ToString();
            lock (sessionLock)
            {
                BridgeSession existing;
                if (sessions.TryGetValue(key, out existing))
                {
                    return existing;
                }
                Socket upstream = new Socket(remoteAddress.AddressFamily, SocketType.Dgram, ProtocolType.Udp);
                try
                {
                    if (remoteAddress.AddressFamily == AddressFamily.InterNetworkV6)
                    {
                        upstream.Bind(new IPEndPoint(IPAddress.IPv6Any, 0));
                    }
                    else
                    {
                        upstream.Bind(new IPEndPoint(IPAddress.Any, 0));
                    }
                    upstream.Connect(new IPEndPoint(remoteAddress, remotePort));
                    upstream.ReceiveTimeout = 500;
                }
                catch
                {
                    upstream.Close();
                    throw;
                }
                BridgeSession session = new BridgeSession();
                session.Key = key;
                session.Client = client;
                session.Upstream = upstream;
                sessions[key] = session;
                Thread reader = new Thread(new ThreadStart(delegate { ReadFromServer(session); }));
                reader.IsBackground = true;
                reader.Name = "AstroBridge-Upstream-" + key;
                reader.Start();
                Log("新玩家会话 " + key);
                return session;
            }
        }

        private void ReadFromServer(BridgeSession session)
        {
            byte[] buffer = new byte[65535];
            while (running && session.Active)
            {
                try
                {
                    int received = session.Upstream.Receive(buffer);
                    if (received > 0)
                    {
                        listener.SendTo(buffer, received, SocketFlags.None, session.Client);
                        Interlocked.Add(ref packetsToClient, 1);
                    }
                }
                catch (SocketException ex)
                {
                    if (ex.SocketErrorCode == SocketError.TimedOut ||
                        ex.SocketErrorCode == SocketError.WouldBlock) continue;
                    if (!running) break;
                    break;
                }
                catch (ObjectDisposedException)
                {
                    break;
                }
                catch (Exception)
                {
                    break;
                }
            }
            lock (sessionLock)
            {
                BridgeSession current;
                if (sessions.TryGetValue(session.Key, out current) && current == session)
                {
                    sessions.Remove(session.Key);
                }
            }
            session.Active = false;
            try { session.Upstream.Close(); }
            catch { }
        }

        private void RefreshCounters()
        {
            int sessionCount;
            lock (sessionLock) { sessionCount = sessions.Count; }
            countersLabel.Text = string.Format(
                CultureInfo.InvariantCulture,
                "映射 {0}  ·  发送 {1}  ·  接收 {2}",
                sessionCount,
                Interlocked.Read(ref packetsToServer),
                Interlocked.Read(ref packetsToClient));
        }

        private void StopBridge(bool updateUi)
        {
            running = false;
            Socket oldListener = listener;
            listener = null;
            if (oldListener != null)
            {
                try { oldListener.Close(); }
                catch { }
            }
            lock (sessionLock)
            {
                foreach (BridgeSession session in sessions.Values)
                {
                    session.Active = false;
                    try { session.Upstream.Close(); }
                    catch { }
                }
                sessions.Clear();
            }
            Thread oldThread = acceptThread;
            acceptThread = null;
            if (oldThread != null && oldThread.IsAlive && oldThread != Thread.CurrentThread)
            {
                try { oldThread.Join(500); }
                catch { }
            }
            if (updateUi && !IsDisposed && !Disposing)
            {
                if (InvokeRequired)
                {
                    try { BeginInvoke(new Action(delegate { StopBridge(true); })); }
                    catch { }
                    return;
                }
                SetRunningUi(false);
                SetStatus("已停止", ColorMuted);
                Log("桥接已停止");
            }
            else if (!IsDisposed && !Disposing && !InvokeRequired)
            {
                SetRunningUi(false);
            }
        }
    }

    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            BridgeConfig config = BridgeConfig.Load(args);
            Application.Run(new MainForm(config));
        }
    }
}
