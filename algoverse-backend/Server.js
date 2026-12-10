// server.js
const express = require('express');
const mongoose = require('mongoose');
const bcrypt = require('bcryptjs');
const dotenv = require('dotenv');
const cors = require('cors');
const { check, validationResult } = require('express-validator');
const jwt = require('jsonwebtoken');

dotenv.config();

for (const key of ['MONGO_URI', 'JWT_SECRET']) {
    if (!process.env[key]) {
        console.error(`Backend ERROR: ${key} is not set.`);
        process.exit(1);
    }
}

const app = express();

// --- CORS ---
// FRONTEND_URL can hold several origins separated by commas
const allowedOrigins = (process.env.FRONTEND_URL || 'http://localhost:8080')
    .split(',')
    .map(url => url.trim().replace(/\/+$/, ''));

app.use(cors({ origin: allowedOrigins, credentials: true }));
app.use(express.json());
console.log('Backend: CORS enabled for', allowedOrigins);

// --- User model ---
const UserSchema = new mongoose.Schema({
    name: { type: String, required: true, trim: true },
    email: { type: String, required: true, unique: true, trim: true, lowercase: true },
    password: { type: String, required: true },
    date: { type: Date, default: Date.now }
});

UserSchema.pre('save', async function () {
    if (!this.isModified('password')) return;
    this.password = await bcrypt.hash(this.password, await bcrypt.genSalt(10));
});

UserSchema.methods.matchPassword = function (enteredPassword) {
    return bcrypt.compare(enteredPassword, this.password);
};

const User = mongoose.model('User', UserSchema);

// --- Helpers ---
const authMiddleware = (req, res, next) => {
    const token = req.header('x-auth-token');
    if (!token) return res.status(401).json({ msg: 'No token, authorization denied' });
    try {
        req.user = jwt.verify(token, process.env.JWT_SECRET).user;
        next();
    } catch (err) {
        res.status(401).json({ msg: 'Token is not valid' });
    }
};

const signToken = user =>
    jwt.sign({ user: { id: user.id, name: user.name } }, process.env.JWT_SECRET, { expiresIn: '1h' });

const validate = (req, res, next) => {
    const errors = validationResult(req);
    if (errors.isEmpty()) return next();
    res.status(400).json({ errors: errors.array().map(e => ({ msg: e.msg, param: e.path || e.param })) });
};

// --- Routes ---
app.get('/', (req, res) => res.send('API is running...'));

app.get('/api/auth/user', authMiddleware, async (req, res) => {
    try {
        const user = await User.findById(req.user.id).select('-password');
        if (!user) return res.status(404).json({ msg: 'User not found' });
        res.json(user);
    } catch (err) {
        console.error('Backend ERROR: user route:', err.message);
        res.status(500).json({ msg: 'Server error' });
    }
});

app.post(
    '/api/auth/signup',
    [
        check('name', 'Name is required').trim().notEmpty(),
        check('email', 'Please include a valid email').isEmail(),
        check('password', 'Please enter a password with 8 or more characters').isLength({ min: 8 })
    ],
    validate,
    async (req, res) => {
        const { name, email, password } = req.body;
        const exists = () =>
            res.status(400).json({ errors: [{ msg: 'User already exists', param: 'email' }] });
        try {
            if (await User.findOne({ email: email.toLowerCase() })) return exists();
            const user = await User.create({ name, email, password });
            res.status(201).json({ msg: 'User registered successfully', token: signToken(user), username: user.name });
        } catch (err) {
            if (err.code === 11000) return exists();
            console.error('Backend ERROR: signup:', err.message);
            res.status(500).json({ msg: 'Server error' });
        }
    }
);

app.post(
    '/api/auth/login',
    [
        check('email', 'Please include a valid email').isEmail(),
        check('password', 'Password is required').isString().notEmpty()
    ],
    validate,
    async (req, res) => {
        const { email, password } = req.body;
        try {
            const user = await User.findOne({ email: email.toLowerCase() });
            if (!user || !(await user.matchPassword(password))) {
                return res.status(400).json({ errors: [{ msg: 'Invalid Credentials' }] });
            }
            res.json({ msg: 'Login successful', token: signToken(user), username: user.name });
        } catch (err) {
            console.error('Backend ERROR: login:', err.message);
            res.status(500).json({ msg: 'Server error' });
        }
    }
);

app.post('/api/auth/logout', authMiddleware, (req, res) => {
    res.json({ msg: 'Logout successful. Please remove the token on the client side.' });
});

app.use((err, req, res, next) => {
    console.error('Backend GLOBAL ERROR:', err.stack);
    res.status(err.status || 500).json({ msg: 'Something went wrong on the server.' });
});

// --- Start: connect to the database first, then listen ---
const PORT = process.env.PORT || 5000;

mongoose.connect(process.env.MONGO_URI)
    .then(() => {
        console.log('Backend: MongoDB connected');
        app.listen(PORT, () => console.log(`Backend: server started on port ${PORT}`));
    })
    .catch(err => {
        console.error('Backend ERROR: MongoDB connection:', err.message);
        process.exit(1);
    });
